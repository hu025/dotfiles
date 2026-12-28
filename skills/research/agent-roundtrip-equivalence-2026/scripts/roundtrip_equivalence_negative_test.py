#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
roundtrip_equivalence_negative_test.py —— 往返等价判定器的负控（构造反例 + 变异真实数据）

为什么必须有这个文件
--------------------
判定器是**给别人的输出盖章**的东西。判错会给出一个「看起来很权威的错误结论」：
  - 把内容损坏误判成「口径问题」→ 坏内容被放行（假阳性，最贵）
  - 把口径差异误判成「内容损坏」→ 无谓覆盖重传（假阴性，烧时间）
所以判定器本身必须像 `quota_breaker_negative_test.py` 那样被证伪。

两层证据（2026-12-28 技能里立的规矩）：
  1. **构造反例** —— 证明分类逻辑对（每种损坏都能被认出来）
  2. **变异真实数据** —— 证明真实链路通（拿真章节改坏，看审计器是否报出来）

用法:
  python3 roundtrip_equivalence_negative_test.py
  python3 roundtrip_equivalence_negative_test.py --corpus <本地章节目录>
退出码: 0 = 全部断言通过; 1 = 有断言失败
"""
import argparse
import json
import pathlib
import random
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import roundtrip_equivalence as R  # noqa: E402

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        FAILURES.append((name, detail))
        print("  ✗ %s   %s" % (name, detail))


def build_local(body_text, title="测试标题", chap="09"):
    return "# 第%s章：%s\n\n%s\n\n---\n\n> **爽点**：\n> 1. 占位\n" % (chap, title, body_text)


# ==========================================================================
# 第一层：构造反例 —— 每种损坏都要被认出来
# ==========================================================================
def test_constructed_cases():
    print("\n== 第一层：构造反例（分类逻辑） ==")

    body = "沈渡推开门。\n\n屋里没人。\n\n只有一张停尸床。\n\n床上的白布动了一下。"
    local = build_local(body, "推门", "09")
    title = "推门"

    # --- 真阳性：本地文件全文 vs 平台正文（**内容相同，平台侧没有元数据区**） ---
    # 本地侧是文件全文（含 `---` 之后的元数据区），平台侧只有正文。
    # 判定器必须**自动剥掉本地元数据区**才可能相等 —— 这正是 split_text 的职责。
    # 所以这里传「本地文件全文」和「平台正文」，期望 EQUIVALENT，
    # 且最小放宽级别 ≥ HEAD（因为本地首行是 '# 第09章：推门'，平台是 '第9章 推门'）。
    plat_for_local = "第9章 推门\n\n" + body
    r = R.compare(local, plat_for_local, [], "c_same", title)
    check("本地文件全文 vs 平台正文（内容一致）→ EQUIVALENT + NO_ACTION",
          r["verdict"] == "EQUIVALENT" and r["action"] == "NO_ACTION",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 裸正文完全一致 → STRONG ---
    bare = "沈渡推开门。\n\n屋里没人。"
    r = R.compare(bare, bare, [], "c_bare", title)
    check("裸正文完全一致 → EQUIVALENT/STRONG",
          r["verdict"] == "EQUIVALENT" and r["strength"] == "STRONG",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 本地元数据区必须被剥掉（否则平台侧永远多出内容）---
    body_x, meta_x, _ = R.split_text(local, warn=False)
    check("本地文件被正确拆成正文/元数据（正文不含『爽点』）",
          "爽点" not in body_x and "爽点" in meta_x,
          repr(body_x[-40:]))

    # --- 平台为空稿 ---
    r = R.compare(local, "第9章 推门\n\n", [], "c_empty", title)
    check("平台空稿 → PLATFORM_EMPTY + OVERWRITE",
          r["attribution"]["code"] == "PLATFORM_EMPTY" and r["action"] == "OVERWRITE",
          r["attribution"]["code"])

    # --- 平台残篇（截断） ---
    r = R.compare(local, "第9章 推门\n\n沈渡推开门。\n\n屋里没人。\n", [], "c_trunc", title)
    check("平台残篇 → CONTENT_TAIL_LOST 或 PLATFORM_TRUNCATED + OVERWRITE",
          r["attribution"]["code"] in ("CONTENT_TAIL_LOST", "PLATFORM_TRUNCATED")
          and r["action"] == "OVERWRITE", r["attribution"]["code"])

    # --- 平台内容被篡改（中间替换） ---
    plat = "第9章 推门\n\n沈渡踹开门。\n\n屋里没人。\n\n只有一张停尸床。\n\n床上的白布动了一下。"
    r = R.compare(local, plat, [], "c_edit", title)
    check("内容篡改 → CONTENT_DIFF + OVERWRITE",
          r["attribution"]["code"] == "CONTENT_DIFF" and r["action"] == "OVERWRITE",
          r["attribution"]["code"])

    # --- 平台多出内容（本地是平台前缀） ---
    plat = "第9章 推门\n\n" + body + "\n\n多出来的一段。"
    r = R.compare(local, plat, [], "c_extra", title)
    check("平台多出内容 → CONTENT_EXTRA + OVERWRITE",
          r["attribution"]["code"] == "CONTENT_EXTRA" and r["action"] == "OVERWRITE",
          r["attribution"]["code"])

    # --- 平台多出内容且来自别的章节 → 残影归因 ---
    corpus = [("第08章.txt", "老周说：灯是给死人照的，灯少一盏屋里就暗一格，暗一格那边就有东西找不到路。"),
               ("第10章.txt", "沈渡推开解剖室的门，甲醛味先涌出来，比想象中淡。")]
    residue = "老周说：灯是给死人照的，灯少一盏屋里就暗一格，暗一格那边就有东西找不到路。"
    plat = "第9章 推门\n\n" + body + "\n\n" + residue
    r = R.compare(local, plat, corpus, "c_residue", title)
    check("平台多出他章内容 → RESIDUE_OTHER_CHAPTER + CLEAR_EDITOR_THEN_REUPLOAD",
          r["attribution"]["code"] == "RESIDUE_OTHER_CHAPTER"
          and r["action"] == "CLEAR_EDITOR_THEN_REUPLOAD",
          r["attribution"]["code"])

    # --- 编码损坏 ---
    plat = "第9章 推门\n\n沈渡推开门。\n\n屋里没人。\ufffd\ufffd\ufffd"
    r = R.compare(local, plat, [], "c_enc", title)
    check("含 U+FFFD → ENCODING_CORRUPT + OVERWRITE",
          r["attribution"]["code"] == "ENCODING_CORRUPT" and r["action"] == "OVERWRITE",
          r["attribution"]["code"])

    # --- 假阴性：只有分隔线差异 → 不该要求动作 ---
    local_sep = build_local("沈渡推开门。\n\n---\n\n屋里没人。", "推门", "09")
    plat_sep = "第9章 推门\n\n沈渡推开门。\n\n---\n\n屋里没人。"
    r = R.compare(local_sep, plat_sep, [], "c_sep", title)
    check("仅分隔线差异 → EQUIVALENT + NO_ACTION",
          r["verdict"] == "EQUIVALENT" and r["action"] == "NO_ACTION",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 假阴性：引号样式差异 → 不该要求动作 ---
    local_q = build_local('老周说，"走错就回不来了。"', "引号", "09")
    plat_q = "第9章 引号\n\n老周说，“走错就回不来了。”"
    r = R.compare(local_q, plat_q, [], "c_quote", title)
    check("仅引号样式差异 → EQUIVALENT + NO_ACTION",
          r["verdict"] == "EQUIVALENT" and r["action"] == "NO_ACTION",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 假阴性：零宽字符 + 全角数字 ---
    local_z = build_local("第3盏灯灭了。", "零宽", "09")
    plat_z = "第9章 零宽\n\n第３盏灯灭了。"
    r = R.compare(local_z, plat_z, [], "c_zero", title)
    check("全角数字差异 → EQUIVALENT + NO_ACTION",
          r["verdict"] == "EQUIVALENT" and r["action"] == "NO_ACTION",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 平台侧有标题、本地侧也有 → 头行被对称剥掉后应等价 ---
    r = R.compare(local, "第9章 推门\n\n" + body, [], "c_head", title)
    check("平台头行「第N章 标题」被正确剥离 → EQUIVALENT",
          r["verdict"] == "EQUIVALENT", "%s/%s" % (r["verdict"], r.get("minimal_tier")))

    # --- 阶梯单调性：构造若干组合 ---
    # 判据：equals 必须是「后缀闭包」—— 一旦某级相等，更宽的级必然相等。
    mono_ok = True
    cases = [
        (local, local), (local, "第9章 推门\n\n" + body),
        (local_sep, plat_sep), (local_q, plat_q), (local_z, plat_z),
        (local, plat), (local, "第9章 推门\n\n" + body + "尾巴"),
    ]
    for a, b in cases:
        names, equals, _values = R.apply_ladder(a, b, title)
        first = next((i for i, ok in enumerate(equals) if ok), None)
        if first is not None and not all(equals[first:]):
            mono_ok = False
    check("阶梯单调性（构造组合全部满足后缀闭包）", mono_ok)

    # --- 阶梯单调性判据**自身**的正确性（用已知形状验证）---
    # 这一条是本轮的关键教训：判据写反时输出是「很干净的假警报」，
    # 必须用构造的已知形状来验证判据本身。
    def _guard(equals):
        first = next((i for i, ok in enumerate(equals) if ok), None)
        if first is None:
            return False
        return not all(equals[first:])

    check("单调性判据：形状 [F,F,F,T,T,T] → 不告警", _guard([False, False, False, True, True, True]) is False)
    check("单调性判据：形状 [F,F,T,T,T,T] → 不告警", _guard([False, False, True, True, True, True]) is False)
    check("单调性判据：形状 [T,T,T,T,T,T] → 不告警", _guard([True, True, True, True, True, True]) is False)
    check("单调性判据：形状 [F,T,T,F,T,T] → **要告警**（真值不是后缀）",
          _guard([False, True, True, False, True, True]) is True)
    check("单调性判据：形状 [F,F,F,F,F,T] → 不告警（最宽级才相等）",
          _guard([False, False, False, False, False, True]) is False)

    # --- 空输入 ---
    r = R.compare(local, "", [], "c_emptyplat", title)
    check("平台侧空串 → 被判 PLATFORM_EMPTY（不崩）",
          r["attribution"]["code"] == "PLATFORM_EMPTY", r["attribution"]["code"])

    # --- 本地侧空 ---
    r = R.compare("", "第9章 推门\n\n内容", [], "c_emptyloc", title)
    check("本地侧空串 → 不崩且给出判定", r["verdict"] in ("EQUIVALENT", "DIFFERENT"))

    # --- 中文内容（不是 ASCII 假样） ---
    local_cn = build_local("沈渡把表捏在手里。", "中文", "09")
    plat_cn = "第9章 中文\n\n沈渡把表捏在手里。"
    r = R.compare(local_cn, plat_cn, [], "c_cn", title)
    check("纯中文内容 → EQUIVALENT", r["verdict"] == "EQUIVALENT",
          "%s/%s" % (r["verdict"], r.get("minimal_tier")))


# ==========================================================================
# 第二层：变异真实数据 —— 证明真实链路通
# ==========================================================================
def test_mutation_on_real_data(corpus_dir):
    print("\n== 第二层：变异真实数据（链路通不通） ==")
    d = pathlib.Path(corpus_dir)
    files = sorted(d.glob("第*.txt"))
    if not files:
        print("  (跳过：%s 下没有章节文件)" % corpus_dir)
        return

    src = files[0]
    body, meta, warns = R.extract_local(src)
    title = R.title_of(src)

    # 基线：平台侧 = 本地侧原样 → 必须 EQUIVALENT
    r = R.compare(body, body, [], src.name, title)
    check("基线（本地 vs 本地副本）→ EQUIVALENT",
          r["verdict"] == "EQUIVALENT", r.get("minimal_tier"))

    # 变异 1：真实内容里改一个字 → 必须报 DIFFERENT
    mutated = body.replace("沈", "钱", 1)
    if mutated != body:
        r = R.compare(body, mutated, [], src.name, title)
        check("变异1：真实正文改一个字 → DIFFERENT + OVERWRITE",
              r["verdict"] == "DIFFERENT" and r["action"] == "OVERWRITE",
              r["attribution"]["code"] if r["verdict"] == "DIFFERENT" else "no-diff")
    else:
        print("  (跳过变异1：正文里没有可替换的『沈』)")

    # 变异 2：真实内容尾部截断 → 必须报 OVERWRITE
    cut = body[: int(len(body) * 0.5)]
    r = R.compare(body, cut, [], src.name, title)
    check("变异2：真实正文截半 → DIFFERENT + OVERWRITE",
          r["verdict"] == "DIFFERENT" and r["action"] == "OVERWRITE",
          r["attribution"]["code"] if r["verdict"] == "DIFFERENT" else "no-diff")

    # 变异 3：真实内容里插入一段 → 必须报 OVERWRITE
    ins = body[:100] + "\n\n插进来的一整段内容，用于制造真实差异。\n\n" + body[100:]
    r = R.compare(body, ins, [], src.name, title)
    check("变异3：真实正文插入一段 → DIFFERENT + OVERWRITE",
          r["verdict"] == "DIFFERENT" and r["action"] == "OVERWRITE",
          r["attribution"]["code"] if r["verdict"] == "DIFFERENT" else "no-diff")

    # 变异 4：真实内容加空白 → 必须仍 EQUIVALENT（渲染层）
    spaced = body.replace("\n\n", "\n\n   \n\n")
    r = R.compare(body, spaced, [], src.name, title)
    check("变异4：真实正文加空白 → 仍 EQUIVALENT（不能误报）",
          r["verdict"] == "EQUIVALENT", r.get("minimal_tier"))

    # 变异 5：真实内容把 ASCII 引号换成中文引号 → 必须仍 EQUIVALENT
    if '"' in body:
        q = body.replace('"', "”", 1)
        r = R.compare(body, q, [], src.name, title)
        check("变异5：真实正文换引号样式 → 仍 EQUIVALENT",
              r["verdict"] == "EQUIVALENT", r.get("minimal_tier"))

    # 变异 6：隔离目录 —— 基线与变异必须在不同目录跑（否则互相被扫到）
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)
        (td / "base").mkdir()
        (td / "mut").mkdir()
        shutil.copy(src, td / "base" / src.name)
        mut = src.read_text(encoding="utf-8").replace("沈", "钱", 1)
        (td / "mut" / src.name).write_text(mut, encoding="utf-8")
        b1, _, _ = R.extract_local(td / "base" / src.name)
        b2, _, _ = R.extract_local(td / "mut" / src.name)
        r = R.compare(b1, b2, [], src.name, title)
        check("变异6：隔离目录下基线 vs 变异 → DIFFERENT",
              r["verdict"] == "DIFFERENT", r.get("minimal_tier"))

    # 变异 7：本地抽取器自身 —— 元数据区若出现 '---' 必须告警
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "第99章.txt"
        p.write_text("# 第99章：测试\n\n正文。\n\n---\n\n> **爽点**：\n> 1. x\n\n---\n\n> **其它**：\n> 2. y\n",
                     encoding="utf-8")
        b, m, w = R.extract_local(p)
        check("变异7：元数据区出现 '---' → SEPARATOR_IN_META 告警",
              any("SEPARATOR_IN_META" in x for x in w), str(w))
        check("变异7：元数据区 '---' 不被当正文边界（正文仍是『正文。』）",
              "正文。" in b and "其它" not in b, repr(b[:60]))

    # 变异 8：本地抽取器 —— 标题行必须被识别
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "第98章.txt"
        p.write_text("# 第98章：标题在这\n\n正文。\n\n---\n\n> **x**：y\n", encoding="utf-8")
        b, m, w = R.extract_local(p)
        check("变异8：标题行被识别（HEADER_MISSING 不应出现）",
              not any("HEADER_MISSING" in x for x in w), str(w))
        check("变异8：标题解析正确", R.title_of(p) == "标题在这", R.title_of(p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="/home/saber/.hermes/novels/小说/规则怪谈：我在殡仪馆住了三十年/chapters")
    args = ap.parse_args()

    print("=" * 66)
    print("往返等价判定器 —— 负控")
    print("=" * 66)

    test_constructed_cases()
    test_mutation_on_real_data(args.corpus)

    print("\n" + "=" * 66)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    if FAILURES:
        print("\n失败项:")
        for n, d in FAILURES:
            print("  - %s   %s" % (n, d))
    print("=" * 66)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
