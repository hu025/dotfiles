#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
roundtrip_equivalence.py —— 往返等价判定器（round-trip equivalence classifier）

问题
----
agent 把内容写到外部系统（平台草稿箱、文档服务、DB、CDN）后回读，
「回读值 == 本地值」的判定通常只有一档：**去空白后逐字相等**。
相等就过，不等就报「✗ 不一致」+ 首个差异位置。

这种单档判定会同时犯两类错：
  (a) **假阴性**：差异其实是渲染/格式层的（分隔线、markdown 标记、标题前缀、
      引号样式、零宽字符），内容其实一样 → 却报不一致 → 触发无谓的覆盖重传。
  (b) **假阳性（更贵）**：差异其实是**真内容损坏**（残篇、空稿、编辑器残影、
      编码损坏），但被归到「口径问题」而被放过 → 上层拿到的是坏内容。

本脚本把判定改成**分层阶梯（tier ladder）+ 差异归因（attribution）**：
  1. 逐级施加更宽松的规范化，报告**最小放宽级别** → 等价强度。
  2. 若所有级都不等，**归因**到具体类别，并给出**该做什么动作**。
  3. 全程给出**首个差异位置**和上下文，供人工复核。

阶梯是**累积且单调**的：每级都对两侧施加同一变换 ⇒ 一旦在某级相等，
更宽级必然仍相等。这保证「最小放宽级别」良定义。
（脚本内置单调性自检，非单调会显式告警而不是吞掉。）

来源与依据（2026-12-29 实测 + 论文）
------------------------------------
* CLI-Tool-Bench (arXiv:2604.06742)：多级等价度量 —— Exact Match → Fuzzy Match
  → Semantic Match，逐级放宽，目标是「功能等价」而非「字符串相等」。
* 「Loud Failures, Quiet Failures」(arXiv:2610.10062)：**silent corruption**
  —— 调用成功、payload 形状正确、内容却是错的；agent 对显式错误的察觉率
  91.3%，对「看起来合理的错值」只有 58.8%。→ 需要在**值进入上下文的地方**校验。
* 「Verifying data survived the pipeline round trip」：通用流水线校验（任务绿、
  行数对、schema 合法）**看不见**保住了计数和结构的静默损坏；要在**边界取
  content hash**，并在每一级 stage 两侧各记一次 → 事后能把差异**定位到某一级**。
* isloss (arXiv:2611.15543)：结构合法 ≠ 信息保全；需要区分「目标系统本来就没法
  表达的损失」和「本可以保住却丢了的损失」。

用法
----
  # 单章：本地章节文件 + 平台回读文本文件
  roundtrip_equivalence.py --local 第09章.txt --platform readback_ch9.txt

  # 单章：本地章节文件 + 平台回读（stdin）
  cat plat.txt | roundtrip_equivalence.py --local 第09章.txt --platform -

  # 批量：本地章节目录 + 回读 JSON（{"章号": "平台正文"}）
  roundtrip_equivalence.py --local-dir chapters/ --platform-json readback.json

  # 只做本地侧体检（检查正文抽取是否安全、元数据是否泄漏）
  roundtrip_equivalence.py --local-dir chapters/ --selfcheck

退出码
------
  0 = 全部章节达到 STRONG 或 NORMALIZED 等价，或差异被判为无需动作
  1 = 存在需要动作的差异（CONTENT_* / TRUNCATED / RESIDUE / ENCODING）
  2 = 用法/输入错误
"""
import argparse
import difflib
import hashlib
import json
import pathlib
import re
import sys
import unicodedata

# --------------------------------------------------------------------------
# 规范化阶梯（累积、从严到宽）
# --------------------------------------------------------------------------

RE_SEP_LINE = re.compile(r"(?m)^[ \t]*-{3,}[ \t]*$")
RE_MD_EMPH = re.compile(r"\*\*")
RE_MD_HEAD = re.compile(r"(?m)^#{1,6}[ \t]+")
RE_BLOCKQ = re.compile(r"(?m)^[ \t]*>[ \t]?")
RE_ZEROWIDTH = re.compile(r"[‎‏‪-‮﻿⁠]")
RE_QUOTE_ANY = re.compile(r"[\"“”‘’「」『』]")
RE_SPACE = re.compile(r"\s")
RE_DIGIT_FULL = re.compile(r"[０-９]")
RE_LETTER_FULL = re.compile(r"[Ａ-Ｚａ-ｚ]")
# 章节头行：本地 `# 第09章：标题` / 平台 `第9章 规矩清单`
RE_CHAPLINE = re.compile(r"^\s*第[0-9０-９一二三四五六七八九十百零〇]+章[ 　:：]*(.*)$")


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 本地文件结构解析：正文区 / 元数据区
# --------------------------------------------------------------------------

def split_text(text: str, warn: bool = True):
    """把「正文 + --- + 元数据」的文件拆成 (body, meta, warnings)。

    ★ **不能用 `t.rfind("\\n---")`。** 本机实测 70 章里 **60 章的正文区本身含
      独立的 `---` 分隔行**（场景分隔线，共 2202 行）；元数据区也可能出现 `---`。
      rfind 会切到最后一个 `---`，若那个 `---` 在元数据区里 → 正文里混进元数据
      → 与平台比必然不等，而且**平台不可能有元数据** → 差异方向反转成
      「平台少字」→ 触发无谓覆盖。

    正确口径（结构化，不靠猜）：
      1. 从文件尾部往回扫，找出**末尾连续元数据块**（非空行都以 `>` 开头，
         允许中间夹 `---`）；
      2. 该块的**第一个 `>` 行**往前回溯（跳过空行），若遇到 `---` 那就是正文边界；
      3. 边界之前的一切都是正文（含正文内部的场景分隔线）。
    """
    warnings = []
    lines = text.split("\n")

    # 1) 定位末尾元数据块
    i = len(lines) - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    if i < 0:
        return text, "", (["EMPTY_FILE: 文件为空"] if warn else [])
    if not lines[i].lstrip().startswith(">"):
        if warn:
            warnings.append("NO_META_REGION: 文件里没有 '>' 元数据区，全文按正文处理")
        return text, "", warnings

    block_end = i
    j = i
    while j >= 0:
        s = lines[j].strip()
        if (not s) or s == "---" or s.startswith(">"):
            j -= 1
            continue
        break
    block_start = j + 1

    first_meta = None
    for k in range(block_start, block_end + 1):
        if lines[k].lstrip().startswith(">"):
            first_meta = k
            break

    # 2) 从第一个 '>' 行往回找正文边界
    boundary = None
    if first_meta is not None:
        b = first_meta - 1
        while b >= 0 and not lines[b].strip():
            b -= 1
        if b >= 0 and lines[b].strip() == "---":
            boundary = b

    if boundary is None:
        if warn:
            warnings.append("NO_SEPARATOR: 找不到独立的 '---' 分隔行，正文边界不可靠")
        body = "\n".join(lines[:first_meta]) if first_meta is not None else text
        meta = "\n".join(lines[first_meta:]) if first_meta is not None else ""
        return body, meta, warnings

    body = "\n".join(lines[:boundary])
    meta = "\n".join(lines[boundary + 1:])

    if any(l.strip() == "---" for l in meta.split("\n")):
        warnings.append("SEPARATOR_IN_META: 元数据区内还有 '---' 行，正文边界有歧义"
                        "（已按最靠后的合法边界切分）")

    # 3) 本地侧体检
    body_lines = [l for l in body.split("\n") if l.strip()]
    if not body_lines or not body_lines[0].lstrip().startswith("#"):
        warnings.append("HEADER_MISSING: 正文首行不是 '# 第NN章：标题'，平台侧头部剥离会失配")
    if any(l.strip().startswith(">") for l in body_lines):
        warnings.append("METADATA_LEAK: 正文区出现 '>' 引用行，疑似元数据混入正文")

    return body, meta, (warnings if warn else [])


def extract_local(path: pathlib.Path):
    """读文件并拆分正文/元数据。返回 (body, meta, warnings)。"""
    return split_text(path.read_text(encoding="utf-8"), warn=True)


def title_of(path: pathlib.Path) -> str:
    first = path.read_text(encoding="utf-8").split("\n", 1)[0]
    m = re.match(r"#\s*第\d+章[：:]\s*(.+)", first)
    return m.group(1).strip() if m else ""


# --------------------------------------------------------------------------
# 阶梯
# --------------------------------------------------------------------------

def s00_raw(s: str) -> str:
    """S00: 原样。"""
    return s


def s01_render(s: str) -> str:
    """S01: 去渲染层痕迹 —— 分隔线、markdown 强调、标题井号、引用前缀。"""
    s = RE_SEP_LINE.sub("\n", s)
    s = RE_MD_EMPH.sub("", s)
    s = RE_MD_HEAD.sub("", s)
    s = RE_BLOCKQ.sub("", s)
    return s


def _strip_head_line(lines):
    """若首行形如「第N章 标题」（可带 markdown 井号前缀），剥掉整行。

    返回 (剩余文本, 是否剥掉)。
    """
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines):
        return "\n".join(lines), False
    probe = lines[i].lstrip()
    if probe.startswith("#"):
        probe = probe.lstrip("#").lstrip()
    if not RE_CHAPLINE.match(probe):
        return "\n".join(lines), False
    return "\n".join(lines[i + 1:]), True


def s02_head_pair(local: str, platform: str, title: str = ""):
    """S02: 剥「章节头行」——**成对**变换。

    ★ **必须两侧对称地剥**，否则破坏阶梯单调性（两侧原本相等，只剥一侧反而不等）。
    只有**两侧首行都**形如「第N章…」时才一起剥；否则两侧都不动
    （宁可报「不一致」也不制造伪差异）。
    """
    ll = local.split("\n")
    pl = platform.split("\n")
    lstripped, lok = _strip_head_line(ll)
    pstripped, pok = _strip_head_line(pl)
    if lok and pok:
        return lstripped, pstripped
    return local, platform


def s03_whitespace(s: str) -> str:
    """S03: 去所有空白。"""
    return RE_SPACE.sub("", s)


def s04_quotes(s: str) -> str:
    """S04: 引号样式归一（ASCII \" 与中文引号视作等价）。"""
    return RE_QUOTE_ANY.sub("Q", s)


def s05_unicode(s: str) -> str:
    """S05: 零宽字符、全角数字/字母、兼容字符归一。"""
    s = RE_ZEROWIDTH.sub("", s)
    s = RE_DIGIT_FULL.sub(lambda m: chr(ord(m.group(0)) - 0xFEE0), s)
    s = RE_LETTER_FULL.sub(lambda m: chr(ord(m.group(0)) - 0xFEE0), s)
    return unicodedata.normalize("NFKC", s)


# 阶梯定义：(级别名, 变换, 模式)
#   "both" → 两侧都施加同一变换
#   "pair" → 成对变换（自己决定两侧怎么改）
#
# ★ **顺序铁律：行结构类变换必须排在「去空白」之前。**
#   去空白会把换行全删掉 → 之后再也认不出「第N章」头行、独立 `---` 分隔线行。
#   2026-12-29 实测踩到：HEAD 排在 WHITESPACE 之后 → 5/5 章全部误报「真内容差异」。
#
# ★ **对称性铁律：不能只对一侧施加变换。**
#   只剥平台侧头行会破坏单调性（原本相等的两侧会变得不等）。
TIER_LADDER = [
    ("RAW", s00_raw, "both"),
    ("RENDER", s01_render, "both"),
    ("HEAD", s02_head_pair, "pair"),
    ("WHITESPACE", s03_whitespace, "both"),
    ("QUOTES", s04_quotes, "both"),
    ("UNICODE", s05_unicode, "both"),
]

STRONG_TIERS = {"RAW"}
NORMALIZED_TIERS = {"RENDER", "HEAD", "WHITESPACE", "QUOTES", "UNICODE"}


def apply_ladder(local: str, platform: str, title: str = ""):
    """累积施加阶梯。

    返回 (级别名列表, 是否相等列表, 各级之后的值列表)。
    """
    lcur, pcur = local, platform
    names, equals, values = [], [], []
    for name, fn, mode in TIER_LADDER:
        if mode == "both":
            lcur, pcur = fn(lcur), fn(pcur)
        else:
            lcur, pcur = fn(lcur, pcur, title)
        names.append(name)
        equals.append(lcur == pcur)
        values.append((lcur, pcur))
    return names, equals, values


# --------------------------------------------------------------------------
# 差异归因
# --------------------------------------------------------------------------

def _first_diff(a: str, b: str):
    n = min(len(a), len(b))
    k = 0
    while k < n and a[k] == b[k]:
        k += 1
    return k


def _ctx(s: str, k: int, before=25, after=45):
    return s[max(0, k - before): k + after]


def _residue_match(span: str, corpus, exclude_name=None):
    """在语料里找包含 span 的其它章节（编辑器残影归因）。

    corpus 元素可以是 (name, raw) 或 (name, raw, flat)。
    """
    if not span or not corpus:
        return None
    window = span[:60]
    if len(window) < 24:
        return None
    for entry in corpus:
        name, raw = entry[0], entry[1]
        flat = entry[2] if len(entry) > 2 else None
        if exclude_name and exclude_name in name:
            continue
        if window in raw or (flat is not None and window in flat):
            return name
    return None


def attribute(L: str, P: str, local_body: str, plat_body: str, corpus, exclude_name=None):
    """在去空白层面归因。L=本地规范化后, P=平台规范化后。

    判定顺序按**信号特异性**排：越具体的信号越先判，避免被笼统的长度规则吞掉。
    """
    dlen = len(P) - len(L)

    # 1) 平台侧完全为空
    if len(P) == 0:
        return dict(code="PLATFORM_EMPTY", action="OVERWRITE",
                    detail="平台侧为空 → 草稿写入失败", first_diff=0)

    # 2) 编码损坏（信号最特异，先判）
    if "�" in plat_body:
        return dict(code="ENCODING_CORRUPT", action="OVERWRITE",
                    detail="平台侧含 U+FFFD 乱码字符", first_diff=_first_diff(L, P))

    # 3) 本地侧为空 → 是本地问题，不是平台问题
    if len(L) == 0:
        return dict(code="LOCAL_EMPTY", action="CHECK_LOCAL",
                    detail="本地侧为空 → 先查本地文件/抽取逻辑", first_diff=0)

    # 4) 平台侧是本地前缀 → 尾部丢失
    if P and L.startswith(P):
        return dict(code="CONTENT_TAIL_LOST", action="OVERWRITE",
                    detail="平台侧是本地正文的严格前缀，尾部缺失 %d 字" % (len(L) - len(P)),
                    first_diff=len(P))

    # 5) 本地侧是平台前缀 → 平台多出内容
    if P.startswith(L):
        extra = P[len(L): len(L) + 200]
        hit = _residue_match(extra, corpus, exclude_name)
        if hit:
            return dict(code="RESIDUE_OTHER_CHAPTER", action="CLEAR_EDITOR_THEN_REUPLOAD",
                        detail="平台多出的内容匹配《%s》的正文 → 编辑器 ProseMirror state 残影"
                               "（JS 只清 DOM 不够，必须清 state 或重开页）" % hit,
                        first_diff=len(L))
        return dict(code="CONTENT_EXTRA", action="OVERWRITE",
                    detail="平台侧比本地多 %d 字（本地是平台的严格前缀）" % dlen,
                    first_diff=len(L))

    # 6) 长度比例异常 → 截断 / 空稿
    ratio = len(P) / max(1, len(L))
    if ratio < 0.15:
        return dict(code="PLATFORM_EMPTY", action="OVERWRITE",
                    detail="平台侧几乎为空（%d 字 vs 本地 %d 字）→ 草稿写入失败/残篇" % (len(P), len(L)),
                    first_diff=0)
    if ratio < 0.6:
        return dict(code="PLATFORM_TRUNCATED", action="OVERWRITE",
                    detail="平台侧长度只有本地的 %.0f%% → 内容被截断" % (ratio * 100),
                    first_diff=_first_diff(L, P))

    # 7) 差异是否只由渲染层构成
    lr = s03_whitespace(s01_render(local_body))
    pr = s03_whitespace(s01_render(plat_body))
    if lr and lr == pr:
        return dict(code="SEPARATOR_ONLY", action="NO_ACTION",
                    detail="差异仅来自分隔线/渲染标记，内容一致", first_diff=_first_diff(L, P))

    # 8) 差异是否只由引号/全角构成
    lq = s03_whitespace(s04_quotes(s01_render(local_body)))
    pq = s03_whitespace(s04_quotes(s01_render(plat_body)))
    if lq and lq == pq:
        return dict(code="QUOTE_STYLE_ONLY", action="NO_ACTION",
                    detail="差异仅来自引号样式/全角字符，内容一致", first_diff=_first_diff(L, P))

    # 9) 真内容差异
    k = _first_diff(L, P)
    ratio2 = difflib.SequenceMatcher(None, L, P).quick_ratio()
    return dict(code="CONTENT_DIFF", action="OVERWRITE",
                detail="真内容差异，相似度 %.1f%%" % (ratio2 * 100), first_diff=k)


# --------------------------------------------------------------------------
# 单章判定
# --------------------------------------------------------------------------

def compare(local_text: str, plat_body: str, corpus=None, local_name="?", title=""):
    """判定本地内容与平台回读是否等价。

    local_text : 本地**文件全文**（含 `---` 之后的元数据区）
    plat_body  : 平台回读正文
    """
    loc, _meta, warns = split_text(local_text, warn=True)

    names, equals, values = apply_ladder(loc, plat_body, title)

    matched = [names[i] for i, ok in enumerate(equals) if ok]
    first_true = next((i for i, ok in enumerate(equals) if ok), None)

    # 单调性自检：等价集合必须是**后缀闭包** —— 一旦某级相等，所有更宽的级必然相等。
    # ★ 2026-12-29 自踩（三次才写对，**每个都是判据本身的 bug，不是被测代码的 bug**）：
    #   ① 第一版写成 `any(not ok for ok in equals[:first_true])`
    #      —— 逻辑反了：窄级为 False（正常，因为窄级更严）被判成「非单调」，
    #         于是 5/5 正常章节全部误报警。
    #   ② 第二版改成 `all(ok for ok in equals[:first_true])` —— 方向还是反的：
    #         窄级**本来就应该**不等（更严），要求它等于才是错的要求。
    #   ③ 正确判据：`equals` 必须是 [F,F,F,T,T,T] 这种形状（真值是后缀）。
    #         即 first_true 之后必须**全为 True**。
    #   ⇒ 教训：自检断言的**方向**比实现更容易错，且错的时候输出是「很干净的假警报」，
    #      必须用「构造已知形状」来验证判据本身（本轮用 equals=[F,F,F,T,T,T] 反例验证）。
    non_monotonic = False
    if first_true is not None and not all(equals[first_true:]):
        non_monotonic = True

    # 归因用 HEAD 之后的值（头部已对称剥掉，两侧可比）
    lhead, phead = values[2] if len(values) > 2 else (loc, plat_body)
    L = s03_whitespace(lhead)
    P = s03_whitespace(phead)

    res = dict(local=local_name,
               local_sha256=sha256(loc),
               platform_sha256=sha256(plat_body),
               local_len=len(L),
               platform_len=len(P),
               matched_tiers=matched,
               matched_tier=(matched[-1] if matched else None),
               minimal_tier=(names[first_true] if first_true is not None else None),
               equivalent=bool(matched),
               ladder_non_monotonic=non_monotonic,
               warnings=warns)

    if matched:
        res["verdict"] = "EQUIVALENT"
        res["strength"] = "STRONG" if res["minimal_tier"] in STRONG_TIERS else "NORMALIZED"
        res["action"] = "NO_ACTION"
        res["attribution"] = None
        if res["strength"] == "NORMALIZED":
            res["note"] = "内容一致，但渲染层不同（最小放宽级别 %s）" % res["minimal_tier"]
        return res

    res["verdict"] = "DIFFERENT"
    res["strength"] = "NONE"
    attr = attribute(L, P, lhead, phead, corpus, exclude_name=local_name)
    res["action"] = attr["action"]
    res["attribution"] = attr
    res["first_diff"] = attr["first_diff"]
    res["local_ctx"] = _ctx(L, attr["first_diff"])
    res["platform_ctx"] = _ctx(P, attr["first_diff"])
    return res


# --------------------------------------------------------------------------
# 批量入口
# --------------------------------------------------------------------------

def load_corpus(corpus_dir):
    """载入语料：(文件名, 原文, 去空白原文)。用于残影归因。"""
    out = []
    d = pathlib.Path(corpus_dir)
    for f in sorted(d.glob("第*.txt")):
        try:
            t = f.read_text(encoding="utf-8")
        except Exception:
            continue
        out.append((f.name, t, s03_whitespace(t)))
    return out


def chapter_no_from_name(name: str):
    m = re.search(r"第\s*0*(\d+)\s*章", name)
    return int(m.group(1)) if m else None


def main(argv=None):
    ap = argparse.ArgumentParser(description="往返等价判定器")
    ap.add_argument("--local", help="本地章节文件")
    ap.add_argument("--local-dir", help="本地章节目录")
    ap.add_argument("--platform", help="平台回读文本文件（'-' 表示 stdin）")
    ap.add_argument("--platform-json", help="平台回读 JSON：{章号(str/int): 正文}")
    ap.add_argument("--corpus", help="语料目录，用于残影归因（默认与 --local-dir 同）")
    ap.add_argument("--selfcheck", action="store_true", help="只做本地侧体检")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    if not args.local and not args.local_dir:
        ap.error("需要 --local 或 --local-dir")

    corpus = load_corpus(args.corpus or args.local_dir) if (args.corpus or args.local_dir) else []

    plat_map = {}
    if args.platform_json:
        plat_map = json.loads(pathlib.Path(args.platform_json).read_text(encoding="utf-8"))
    elif args.platform:
        txt = sys.stdin.read() if args.platform == "-" else \
            pathlib.Path(args.platform).read_text(encoding="utf-8")
        plat_map = {"_": txt}

    results = []
    warnings_all = []

    if args.local:
        p = pathlib.Path(args.local)
        title = title_of(p)
        plat = plat_map.get("_")
        if plat is None:
            n = chapter_no_from_name(p.name)
            plat = plat_map.get(str(n)) if n is not None else None
        if plat is None:
            plat = plat_map.get(p.name)
        if plat is None:
            print("找不到 %s 的平台回读（可用 key: %s）" % (p.name, list(plat_map)[:8]), file=sys.stderr)
            return 2
        r = compare(p.read_text(encoding="utf-8"), plat, corpus, p.name, title)
        results.append(r)
    else:
        d = pathlib.Path(args.local_dir)
        for f in sorted(d.glob("第*.txt")):
            body, meta, warns = extract_local(f)
            if warns:
                warnings_all += [(f.name, w) for w in warns]
            n = chapter_no_from_name(f.name)
            plat = plat_map.get(str(n)) if n is not None else None
            if plat is None:
                continue
            r = compare(f.read_text(encoding="utf-8"), plat, corpus, f.name, title_of(f))
            r["warnings"] = warns
            results.append(r)

    # ---- 自检模式（无平台数据）----
    if args.selfcheck and not results:
        out = dict(mode="selfcheck",
                   files=len(list(pathlib.Path(args.local_dir).glob("第*.txt"))) if args.local_dir else 1,
                   warnings=[dict(file=f, warning=w) for f, w in warnings_all])
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print("== 本地侧体检 ==")
            print("文件数: %s" % out["files"])
            if not warnings_all:
                print("✓ 无告警")
            for f, w in warnings_all:
                print("  [%s] %s" % (f, w))
        return 0

    need_action = [r for r in results if r["action"] != "NO_ACTION"]
    nonmono = [r for r in results if r.get("ladder_non_monotonic")]
    summary = dict(
        total=len(results),
        equivalent=sum(1 for r in results if r["verdict"] == "EQUIVALENT"),
        strong=sum(1 for r in results if r.get("strength") == "STRONG"),
        normalized=sum(1 for r in results if r.get("strength") == "NORMALIZED"),
        different=sum(1 for r in results if r["verdict"] == "DIFFERENT"),
        need_action=len(need_action),
        ladder_non_monotonic=len(nonmono),
        results=results,
        warnings=[dict(file=f, warning=w) for f, w in warnings_all],
    )

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("== 往返等价判定 ==")
        print("章节 %d | 等价 %d（逐字 %d / 仅渲染层不同 %d） | 差异 %d | 需动作 %d"
              % (summary["total"], summary["equivalent"], summary["strong"],
                 summary["normalized"], summary["different"], summary["need_action"]))
        if nonmono:
            print("!! 阶梯单调性告警：%d 章（实现 bug，必须查）" % len(nonmono))
        print()
        for r in results:
            tag = "✓" if r["verdict"] == "EQUIVALENT" else "✗"
            print("%s %-14s 最小放宽=%-15s 本地=%-5d 平台=%-5d 动作=%s"
                  % (tag, r["local"], r.get("minimal_tier") or "-", r["local_len"],
                     r["platform_len"], r["action"]))
            if r["verdict"] != "EQUIVALENT":
                a = r["attribution"]
                print("     归因: %s — %s" % (a["code"], a["detail"]))
                print("     首个差异 @%d" % a["first_diff"])
                print("       本地  : %r" % r["local_ctx"])
                print("       平台  : %r" % r["platform_ctx"])
            for w in (r.get("warnings") or []):
                print("     ⚠ %s" % w)
        if summary["warnings"]:
            print()
            print("== 本地侧体检告警 ==")
            for w in summary["warnings"]:
                print("  [%s] %s" % (w["file"], w["warning"]))

    return 1 if need_action else 0


if __name__ == "__main__":
    sys.exit(main())
