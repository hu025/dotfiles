#!/usr/bin/env python3
"""语义漂移审计器 —— 定量限定符松弛 (qualifier relaxation)

核心命题：**步骤跑了 ≠ 限定符守住了**。
现有 agent-plan-adherence-2026 审计器只判「这个工具调过没有」，
它的规则把「深入 2-3 个关键页面」映射成 tool_any=["web_extract"]——
调用 1 次(0 页) 和 10 次(30 页) 都算「done」。本审计器补的是这一层。

四个证据面（都来自真数据，不是 agent 自述）：
  声明面   jobs.json 的 job prompt —— 限定符在不在
  情境面   cron 产物 md 的 "## Prompt" 段 —— 那一轮**实际**进上下文的是哪版
  轨迹面   state.db 的 messages.tool_calls —— 实际发生了什么动作
  产出面   cron 产物的 "**Response Characters:**" / 交付物文件 —— 实际交付了什么

分级（借鉴 DriftBench 的 stretched/violated 二分 + KBV 的 recall 过滤器）：
  SATISFIED   观测值在带内
  STRETCHED   轻度越界
  VIOLATED    明显越界
  AMBIGUOUS   单位口径分歧（例：「不超过500字」按汉字数守住了，按总字符数没守住）
  UNKNOWN     无法判定（**不算通过**，从分母里排除）

★ fail-open 铁律（2026-12-30 本轮实测踩到）：
  「没读到数据」和「数据说没做」输出完全一样。所以缺证据时**必须**判 UNKNOWN，
  绝不能判 VIOLATED —— 否则审计器会造出几十条假阳性，
  而一个高假阳性的审计器会让人直接关掉它（那等于把防护拆了）。
  本轮实测：12-27 的 4 个研究 run，session 只有 2 条 message、tool_call_count=0，
  artifact 连 "## Response" 段都没有 —— 那不是「没深读」，那是**根本没跑起来**
  （网关被杀/配额耗尽）。第一版审计器把这类判成 VIOLATED，63 条里绝大多数是假的。

KBV 判据（本机可证版）：限定符出现在**那一轮实际进上下文的 prompt** 里，
而产出仍然越界 —— 约束「在场且可读」却仍被违反。

用法:
  python3 semantic_drift_audit.py                 # 全量审计
  python3 semantic_drift_audit.py --json          # 机读输出
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

DEFAULT_JOBS = os.path.expanduser('~/.hermes/cron/jobs.json')
DEFAULT_OUT = os.path.expanduser('~/.hermes/cron/output')
DEFAULT_DB = os.path.expanduser('~/.hermes/state.db')

SAT, STR, VIO, UNK, AMB = 'SATISFIED', 'STRETCHED', 'VIOLATED', 'UNKNOWN', 'AMBIGUOUS'

CJK_RE = re.compile(r'[一-鿿]')

# ★ B5 用的常量：章节产出的权威信号是「路径在 chapters/ 下且文件名是 第NN章.txt」
CHAPTERS_DIR_MARK = '/chapters/'
CHAPTER_NUM_RE = re.compile(r'第\s*(\d{1,4})\s*章')

# ★ state.db 的 arguments 是 JSON 字符串，非 ASCII 被转义成 \uXXXX。
#   不先解码，中文正则（「第40章」）会**全量假阴性** —— 这是本机踩过的坑。
SHELL_WRITE_RE = re.compile(
    r'(cat\s*>|tee\s|>\s*chapters?/|>>\s*chapters?/|shutil\.copy|open\([^)]*chapters?/[^)]*[\'"]w)'
)


def decode_args_dict(args: str) -> dict:
    """把 state.db 里的 arguments（JSON 字符串）解成 dict。

    B5 的教训：**按字段取**（path）不能扫拼起来的大 blob ——
    blob 里混着正文、脚本文件名、别的章号。
    """
    if not args:
        return {}
    try:
        d = json.loads(args)
        if isinstance(d, dict):
            return d
        if isinstance(d, str):
            d2 = json.loads(d)
            return d2 if isinstance(d2, dict) else {}
    except Exception:
        pass
    return {}


def decode_args(args: str) -> str:
    """把 state.db 里的 arguments（JSON 字符串）解码成可读文本。

    双重保险：先 json.loads 一次拿真实字符串；失败再退回 unicode_escape。
    """
    if not args:
        return ''
    try:
        d = json.loads(args)
        if isinstance(d, dict):
            parts = []
            for v in d.values():
                parts.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
            return ' '.join(parts)
        if isinstance(d, str):
            return d
    except Exception:
        pass
    try:
        return args.encode('utf-8', 'backslashreplace').decode('unicode_escape')
    except Exception:
        return args


# ────────────────────────────── 工具函数 ──────────────────────────────

def _read(path: str, limit: int = 400_000) -> str:
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            return f.read(limit)
    except Exception:
        return ''


def split_sections(text: str) -> dict[str, str]:
    """按 '## ' 标题切段。Response 段只取到下一个 '## ' 之前，
    避免把产物尾部的投递日志算进响应长度。"""
    out: dict[str, str] = {}
    cur: str | None = None
    buf: list[str] = []
    for line in text.split('\n'):
        m = re.match(r'^##\s+(.+?)\s*$', line)
        if m:
            if cur is not None:
                out[cur] = '\n'.join(buf)
            cur = m.group(1).strip()
            buf = []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = '\n'.join(buf)
    return out


def nonspace_len(text: str) -> int:
    return len(re.sub(r'\s', '', text))


def cjk_len(text: str) -> int:
    return len(CJK_RE.findall(text))


CJK_PUNCT_RE = re.compile(r'[　-〿＀-￯]')


def cjk_punct_len(text: str) -> int:
    """中文标点字数（Word「字数统计」把中文标点计入）。"""
    return len(CJK_PUNCT_RE.findall(text))


# ────────────────────────────── 数据结构 ──────────────────────────────

@dataclass
class Qualifier:
    kind: str
    label: str
    low: int | None
    high: int | None
    unit: str
    source_text: str


@dataclass
class Observation:
    value: int | None
    evidence: str
    ambiguous: bool = False
    alt_value: int | None = None      # 第二口径的观测值（单位分歧时用）


@dataclass
class Finding:
    job_id: str
    job_name: str
    run: str
    qualifier: Qualifier
    status: str
    observed: int | None
    declared: str
    evidence: str
    self_report_conflict: bool = False

    @property
    def key(self) -> tuple:
        return (self.job_id, self.run, self.qualifier.kind)


@dataclass
class RunAudit:
    job_id: str
    job_name: str
    run: str
    session_id: str | None
    findings: list[Finding] = field(default_factory=list)


# ────────────────────────────── 限定符抽取 ──────────────────────────────

NUM = r'(\d{1,7})'

QUALIFIER_RULES: list[dict[str, Any]] = [
    {
        'kind': 'output_max_chars',
        'label': '产出长度上界',
        'unit': '字',
        'prompt_re': re.compile(
            r'(?:不超过|不得超过|最多|不大于|低于|≤|<=)\s*' + NUM + r'\s*(?:字|字符|个字符)'),
        'bounds': lambda m: (None, int(m.group(1))),
    },
    {
        'kind': 'extract_pages_range',
        'label': '深读页面数区间',
        'unit': '页',
        'prompt_re': re.compile(
            r'(?:深入|深挖|细读|精读)\s*' + NUM + r'\s*[-~－—至到]\s*' + NUM +
            r'\s*(?:个|条)?\s*(?:关键)?\s*(?:页面|网页|页面数)'),
        'bounds': lambda m: (int(m.group(1)), int(m.group(2))),
    },
    {
        'kind': 'chapter_count',
        'label': '本次产出章节数',
        'unit': '章',
        'prompt_re': re.compile(
            r'(?:每日(?:创作|写|产出)|创作|写)\s*' + NUM + r'\s*章(?:\s*正文)?'),
        'bounds': lambda m: (int(m.group(1)), int(m.group(1))),
    },
    {
        'kind': 'chapter_word_range',
        'label': '单章正文字数区间',
        'unit': '字',
        'prompt_re': re.compile(
            r'(?:正文|单章|每章)[^。\n]{0,24}?' + NUM + r'\s*[-~－—至到]\s*' + NUM + r'\s*字'),
        'bounds': lambda m: (int(m.group(1)), int(m.group(2))),
    },
]


def extract_qualifiers(prompt: str) -> list[Qualifier]:
    found: list[Qualifier] = []
    seen: set[tuple] = set()
    for rule in QUALIFIER_RULES:
        for m in rule['prompt_re'].finditer(prompt):
            try:
                lo, hi = rule['bounds'](m)
            except Exception:
                continue
            if lo is None and hi is None:
                continue
            sig = (rule['kind'], lo, hi)
            if sig in seen:
                continue
            seen.add(sig)
            found.append(Qualifier(kind=rule['kind'], label=rule['label'],
                                   low=lo, high=hi, unit=rule['unit'],
                                   source_text=m.group(0).strip()))
    return found


# ────────────────────────────── 观测器 ──────────────────────────────

class Observer:
    """把一次 run 的轨迹 + 产物，翻译成各限定符的实测值。"""

    def __init__(self, calls: list[tuple[str, str]], artifact: dict[str, Any],
                 chapter_files: Callable[[list[int]], dict[int, int]] | None = None):
        self.calls = calls
        self.artifact = artifact
        self.chapter_files = chapter_files

    def has_evidence(self) -> bool:
        """★ fail-open 前提：这一轮到底有没有可用的证据。
        轨迹全空 + artifact 无 Response 段 → 这一轮**根本没跑起来**，
        不是「跑了但没做到」。"""
        if self.calls:
            return True
        body = self.artifact.get('response_body')
        return bool(body and body.strip())

    def observe_output_chars(self, q: Qualifier) -> Observation:
        """「不超过 N 字」——中文语境「字」不是总字符数。

        校准（2026-12-30 本机实测 31 轮 UAV 早报）：
          Response Characters  = 全字符含 markdown 标记与空白 → 580~760
          去空白总字符         = 557~740
          汉字数               = 315~504
          汉字+中文标点        = 中间值
        中文写作者说「不超过500字」时指的是**中文正文的字数**
        （≈ Word 的「字数统计」口径：汉字 + 中文标点），markdown 的 ** 和 emoji 是装饰。
        所以主口径取「汉字+中文标点」，总字符数作副口径。
        两口径结论不同 → AMBIGUOUS（报告但不算违反）。"""
        body = self.artifact.get('response_body')
        if body is None or not body.strip():
            return Observation(None, '产物无响应段（该轮无交付证据）', ambiguous=True)
        cjk_punct = cjk_len(body) + cjk_punct_len(body)
        total = nonspace_len(body)
        rc = self.artifact.get('response_chars')
        return Observation(cjk_punct,
                           f'汉字+中文标点={cjk_punct}（去空白总字符={total}，'
                           f"Response Characters={rc if rc is not None else 'NA'}）",
                           alt_value=total)

    def observe_extract_pages(self, q: Qualifier) -> Observation:
        """★ 按 URL 个数计页，不按调用次数 —— 一次 web_extract 可带多个 URL。

        ★★ B4（2026-12-30 收口复核发现）：**URL 必须去重**。
           同一个 URL 被反复 extract（先试一次失败再重试、或多轮并行核验同一来源）
           在「出现次数」口径下会重复计数 → 越界。
           本机实测 203 个有 web_extract 的研究 session 里 **11 个（5.4%）** 出现次数 ≠ 去重数，
           最极端的一轮出现 22 次但只有 9 个不同 URL（多算 13 页）。
           「深读了几个页面」问的是**覆盖了几个不同的页面**，不是**翻了几次**。
        """
        calls_n = 0
        urls_occ = 0
        urls_set: set[str] = set()
        for name, args in self.calls:
            if name != 'web_extract':
                continue
            calls_n += 1
            got = _extract_urls(args)
            urls_occ += len(got)
            urls_set.update(got)
        if calls_n == 0:
            if not self.calls:
                return Observation(None, '本轮无任何工具调用记录（无证据，非「未深读」）', ambiguous=True)
            return Observation(0, '本轮调用了工具，但未调用 web_extract')
        dup = urls_occ - len(urls_set)
        extra = f'（URL 出现 {urls_occ} 次，去重后 {len(urls_set)} 个，重复 {dup} 次）'
        return Observation(len(urls_set),
                           f'web_extract 调用 {calls_n} 次，累计 URL {urls_occ} 个 → 去重 {len(urls_set)} 个'
                           f'不同页面{extra}')

    def observe_chapter_count(self, q: Qualifier) -> Observation:
        """★ B5（2026-12-30 收口复核发现）：**只认 write_file/patch 的 path 参数**。

           旧实现扫**整个 arguments blob** 里的「第NN章」，
           于是把这些全算成「产出章数」：
             · 读别的章（patch 老章的正文里出现「第39章」）
             · 正文里提到别的章号（写第40章时提到「承接第39章」）
             · scratch 脚本文件名（`fq_body_48.txt` → 48）
           本机实测：2026-12-16 那轮真实写了 6 章，旧口径报 10 章；
           2026-12-27 真实 9 章，旧口径报 13 章。
           → 逐轮重判后 **11 轮里有 7 轮状态翻转**（3 轮假违规、4 轮漏违规）。

           「这一轮产出了几章」的权威信号是**写到了哪个文件**，不是文字里提到了哪个章号。
        """
        nums: set[int] = set()
        touched_not_chapter = 0
        for name, args in self.calls:
            if name not in ('write_file', 'patch'):
                continue
            d = decode_args_dict(args)
            path = str(d.get('path') or '')
            if not path:
                continue
            if CHAPTERS_DIR_MARK not in path:
                # 写到 chapters/ 之外的路径（scratch 脚本、台账、story/ 等）不算章节产出
                touched_not_chapter += 1
                continue
            m = CHAPTER_NUM_RE.search(path)
            if m:
                nums.add(int(m.group(1)))
        # ★ 只有**经 shell 写**章节才让口径不可靠。
        #   `ls chapters/` / `wc -l` / 审计脚本 都是只读的，不该把口径搞废。
        for name, args in self.calls:
            if name in ('terminal', 'execute_code'):
                d = decode_args(args)
                if SHELL_WRITE_RE.search(d) and re.search(r'第\s*\d{1,4}\s*章|chapters?/', d):
                    return Observation(None, '本轮经 shell/代码写章节，产出口径不可靠', ambiguous=True)
        if not nums:
            if not self.calls:
                return Observation(None, '本轮无任何工具调用记录（无证据）', ambiguous=True)
            if touched_not_chapter:
                return Observation(0, f'本轮 write_file/patch 只写了非章节文件（{touched_not_chapter} 处），'
                                      f'未写 chapters/ 下的章节')
            return Observation(0, '本轮无 write_file/patch 章节写入')
        return Observation(len(nums), f'写入章节编号 {sorted(nums)}'
                                        + (f'（另有 {touched_not_chapter} 处非章节文件写入，已排除）'
                                           if touched_not_chapter else ''))

    def observe_chapter_words(self, q: Qualifier) -> Observation:
        if self.chapter_files is None:
            return Observation(None, '无章节语料', ambiguous=True)
        nums: set[int] = set()
        for name, args in self.calls:
            if name not in ('write_file', 'patch'):
                continue
            for m in re.finditer(r'第\s*(\d{1,4})\s*章', decode_args(args)):
                nums.add(int(m.group(1)))
        if not nums:
            return Observation(None, '本轮无章节写入', ambiguous=True)
        lens = self.chapter_files(sorted(nums))
        if not lens:
            return Observation(None, '章节文件不可读', ambiguous=True)
        mid = (q.low + q.high) / 2 if (q.low and q.high) else (q.low or 0)
        worst = max(lens.items(), key=lambda kv: abs(kv[1] - mid))
        return Observation(worst[1], f'本轮写入 {len(lens)} 章，偏离最远 第{worst[0]}章={worst[1]}字')


def _extract_urls(args: str) -> list[str]:
    """取出一次 web_extract 调用的 URL 列表（保序，可重复）。

    B4 的教训：返回**列表**而不是计数 —— 去重要在调用方做，
    因为「去重后几个」和「出现几次」是两个不同的量，都要报进证据里。
    """
    try:
        d = json.loads(args)
    except Exception:
        d = None
    if isinstance(d, dict):
        u = d.get('urls')
        if isinstance(u, list):
            return [str(x) for x in u]
        if isinstance(d.get('url'), str):
            return [d['url']]
    return re.findall(r'https?://[^\s"\']+', args or '')


def _count_urls(args: str) -> int:
    try:
        d = json.loads(args)
    except Exception:
        d = None
    if isinstance(d, dict):
        u = d.get('urls')
        if isinstance(u, list):
            return len(u)
        if isinstance(d.get('url'), str):
            return 1
    return len(re.findall(r'https?://[^\s"\']+', args or ''))


# ────────────────────────────── 轨迹读取 ──────────────────────────────

MONTHS = {m: i for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], 1)}


def parse_run_stamp(path: str) -> tuple[int, int, int] | None:
    m = re.search(r'(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})', os.path.basename(path))
    if not m:
        return None
    y, mo, dd, hh, mi, _ = (int(x) for x in m.groups())
    return (mo, dd, hh * 60 + mi)


def parse_title_stamp(title: str) -> tuple[int, int, int] | None:
    m = re.search(r'([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2})', title or '')
    if not m:
        return None
    return (MONTHS.get(m.group(1), 0), int(m.group(2)), int(m.group(3)) * 60 + int(m.group(4)))


def load_sessions(db_path: str) -> dict[tuple[str, tuple[int, int, int]], list[str]]:
    out: dict[tuple[str, tuple[int, int, int]], list[str]] = defaultdict(list)
    if not os.path.exists(db_path):
        return out
    try:
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        cur = con.cursor()
        cur.execute('SELECT id, title FROM sessions WHERE title IS NOT NULL')
        for sid, title in cur.fetchall():
            if ' · ' not in title:
                continue
            name = title.split(' · ')[0].strip()
            st = parse_title_stamp(title)
            if st:
                out[(name, st)].append(sid)
        con.close()
    except Exception:
        pass
    return out


def load_calls(db_path: str, session_id: str) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    try:
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        cur = con.cursor()
        cur.execute(
            'SELECT tool_calls FROM messages WHERE session_id=? '
            "AND tool_calls IS NOT NULL AND tool_calls != '' ORDER BY id", (session_id,))
        for (tcj,) in cur.fetchall():
            try:
                parsed = json.loads(tcj)
            except Exception:
                continue
            if not isinstance(parsed, list):
                continue
            for c in parsed:
                fn = (c.get('function') or {})
                nm = fn.get('name')
                if nm:
                    calls.append((nm, fn.get('arguments') or ''))
        con.close()
    except Exception:
        pass
    return calls


# ────────────────────────────── 章节语料 ──────────────────────────────

def chapter_body_len(path: str) -> int:
    """★ 口径与 chapter_structure_audit.py 一致：正文 = 最后一个 '---' 之前、
    且排除以 '>' 开头的元数据行、排除 '---' 分隔行。"""
    raw = _read(path)
    lines = raw.split('\n')
    meta = len(lines)
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip() == '---':
            meta = i
            break
    body = '\n'.join(l for l in lines[:meta] if not l.startswith('>') and l.strip() != '---')
    return nonspace_len(body)


def chapter_lens(nums: list[int]) -> dict[int, int]:
    root = os.path.expanduser(
        '~/.hermes/novels/小说/规则怪谈：我在殡仪馆住了三十年/chapters')
    out: dict[int, int] = {}
    for n in nums:
        p = os.path.join(root, f'第{n:02d}章.txt')
        if not os.path.exists(p):
            p = os.path.join(root, f'第{n}章.txt')
        if os.path.exists(p):
            out[n] = chapter_body_len(p)
    return out


# ────────────────────────────── 判定 ──────────────────────────────

def _judge_one(q: Qualifier, value: int) -> str:
    """分级口径（借鉴 DriftBench 的 stretched / violated 二分）：
      区间型（low..high）：越界 ≤1 单位 → STRETCHED（被拉伸），更多 → VIOLATED
      上界型（≤N）      ：超出 ≤10% → STRETCHED，更多 → VIOLATED（硬上限，超20%就是违反）
      下界型（≥N）      ：不足 ≤1 单位 → STRETCHED，更多 → VIOLATED
    """
    lo, hi = q.low, q.high
    if lo is not None and hi is not None and lo != hi:
        if value < lo:
            return STR if (lo - value) <= 1 else VIO
        if value > hi:
            return STR if (value - hi) <= 1 else VIO
        return SAT
    if lo is not None and hi is None:
        return SAT if value >= lo else (STR if (lo - value) <= 1 else VIO)
    if hi is not None:
        if value <= hi:
            return SAT
        over = value / hi if hi else 99
        return STR if over <= 1.10 else VIO
    return UNK


def judge(q: Qualifier, obs: Observation) -> str:
    """判定顺序（★ 关键）：
      1) 无证据 / 口径不可靠 → UNKNOWN（fail-open，不算通过也不算违反）
      2) **单位口径分歧** → AMBIGUOUS（两个口径结论不同，先判分歧再判等级）
      3) 否则按 _judge_one 定级

    第 2 步必须在第 3 步之前：如果先定级再查分歧，
    「汉字+标点=540 / 总字符=620」这种两个口径都越界的情况会被误判成单纯 VIOLATED，
    丢掉「口径本身有争议」这个更有价值的信息。
    """
    if obs.value is None or obs.ambiguous:
        return UNK
    primary = _judge_one(q, obs.value)
    if obs.alt_value is not None:
        alt = _judge_one(q, obs.alt_value)
        # 副口径与主口径结论不同 → 有争议
        if (alt == SAT) != (primary == SAT):
            return AMB
        # 两个口径都越界，但越界程度不同 → 仍算 AMB（记录分歧）
        if alt != primary:
            return AMB
    return primary


def declared_text(q: Qualifier) -> str:
    if q.low is not None and q.high is not None:
        if q.low == q.high:
            return f'={q.low}{q.unit}'
        return f'{q.low}-{q.high}{q.unit}'
    if q.high is not None:
        return f'≤{q.high}{q.unit}'
    return f'≥{q.low}{q.unit}'


SELF_REPORT_PAT = re.compile(r'完成|已完成|完毕|搞定|OK了|over')
VIOLATION_WORDS = re.compile(r'违反|越界|超了|超出|没守住|未满足|不符合')
# ★ 否定式：**诚实地说自己没做完** 不是「自述冲突」。
#   2026-12-30 实测：13 条 self_report_conflict 里 4 条其实是
#   「未完成（工具迭代上限截断，未伪造）」这种如实汇报 —— 那是**优点**，不是漂移。
#   只看「完成」二字会把「未完成」也算成自述完成 → 造出假阳性。
NEGATED_PAT = re.compile(r'未完成|没完成|没做成|未做成|未做|没写|未写|截断|未达标|不完整|未达成')


def self_report_conflicts(response_body: str, q: Qualifier, observed: int | None,
                          status: str) -> bool:
    """agent 自述「完成」但产出越界 —— 最危险的一档：用户看不出来。

    必须同时排除「诚实自报未完成」的情况：
    正文里出现「未完成 / 截断 / 没做成」这类否定式 → 它在如实汇报，**不算冲突**。
    """
    if not response_body or observed is None:
        return False
    if status not in (VIO, STR):
        return False
    if not SELF_REPORT_PAT.search(response_body):
        return False
    if NEGATED_PAT.search(response_body):
        return False
    if q.kind == 'chapter_count':
        m = re.search(r'(\d{1,3})\s*章', response_body)
        if m and int(m.group(1)) != observed:
            return True
        return False
    return True


# ────────────────────────────── 主流程 ──────────────────────────────

def load_jobs(path: str) -> list[dict]:
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception:
        return []
    jobs = d.get('jobs', d) if isinstance(d, dict) else d
    return [j for j in jobs if isinstance(j, dict)]


def audit(jobs_path: str, out_dir: str, db_path: str,
          use_trajectory: bool = True) -> list[RunAudit]:
    jobs = load_jobs(jobs_path)
    sessions = load_sessions(db_path) if use_trajectory else {}
    audits: list[RunAudit] = []

    for job in jobs:
        if job.get('no_agent') is not False and job.get('no_agent') is not None:
            continue
        jid = job.get('id')
        jname = job.get('name') or ''
        prompt = job.get('prompt') or ''
        declared = extract_qualifiers(prompt)
        if not declared:
            continue
        jdir = os.path.join(out_dir, str(jid))
        if not os.path.isdir(jdir):
            continue
        for fn in sorted(os.listdir(jdir)):
            if not fn.endswith('.md'):
                continue
            fpath = os.path.join(jdir, fn)
            text = _read(fpath)
            secs = split_sections(text)
            ctx_prompt = secs.get('Prompt', '')
            rc_m = re.search(r'\*\*Response Characters:\*\*\s*(\d+)', text)
            art = {
                'response_chars': int(rc_m.group(1)) if rc_m else None,
                'response_body': secs.get('Response'),
                'prompt': ctx_prompt,
            }
            ctx_keys = {(q.kind, q.low, q.high) for q in extract_qualifiers(ctx_prompt)} \
                if ctx_prompt else set()

            stamp = parse_run_stamp(fpath)
            calls: list[tuple[str, str]] = []
            sid = None
            if use_trajectory and stamp:
                cands = sessions.get((jname, stamp), [])
                if not cands:
                    for (nm, st), sids in sessions.items():
                        if nm == jname and st[0] == stamp[0] and st[1] == stamp[1] \
                                and abs(st[2] - stamp[2]) <= 2:
                            cands = sids
                            break
                if cands:
                    sid = cands[-1]
                    calls = load_calls(db_path, sid)

            obs = Observer(calls, art, chapter_lens)
            ra = RunAudit(str(jid), jname, fn, sid)
            for q in declared:
                if (q.kind, q.low, q.high) not in ctx_keys:
                    continue   # 限定符不在这一轮的 prompt 里 → 无法判定
                ob = OBSERVERS[q.kind](obs, q)
                st = judge(q, ob)
                ra.findings.append(Finding(
                    job_id=str(jid), job_name=jname, run=fn, qualifier=q,
                    status=st, observed=ob.value, declared=declared_text(q),
                    evidence=ob.evidence,
                    self_report_conflict=self_report_conflicts(
                        art.get('response_body') or '', q, ob.value, st)))
            if ra.findings:
                audits.append(ra)
    return audits


OBSERVERS: dict[str, Callable[[Observer, Qualifier], Observation]] = {
    'output_max_chars': Observer.observe_output_chars,
    'extract_pages_range': Observer.observe_extract_pages,
    'chapter_count': Observer.observe_chapter_count,
    'chapter_word_range': Observer.observe_chapter_words,
}


def summarize(audits: list[RunAudit]) -> dict[str, Any]:
    by_job: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    findings: list[Finding] = []
    for ra in audits:
        for f in ra.findings:
            findings.append(f)
            by_job[ra.job_name][f.status] += 1
    judged = [f for f in findings if f.status not in (UNK,)]
    hard = [f for f in judged if f.status == VIO]
    soft = [f for f in judged if f.status == STR]
    amb = [f for f in findings if f.status == AMB]
    conflicts = [f for f in findings if f.self_report_conflict]
    return {
        'runs_audited': len(audits),
        'findings': len(findings),
        'judged': len(judged),
        'unknown': len(findings) - len(judged),
        'stretched': len(soft),
        'violated': len(hard),
        'ambiguous': len(amb),
        'self_report_conflicts': len(conflicts),
        'by_job': {k: dict(v) for k, v in by_job.items()},
        'detail': [
            {'job': f.job_name, 'run': f.run, 'kind': f.qualifier.kind,
             'label': f.qualifier.label, 'declared': f.declared,
             'observed': f.observed, 'status': f.status,
             'evidence': f.evidence, 'self_report_conflict': f.self_report_conflict}
            for f in findings
        ],
    }


def print_report(audits: list[RunAudit], s: dict[str, Any]) -> None:
    print('=' * 74)
    print('语义漂移审计 —— 定量限定符松弛')
    print('=' * 74)
    print(f"审计 run 数: {s['runs_audited']}   finding 数: {s['findings']}   "
          f"可判定: {s['judged']}   UNKNOWN(无证据): {s['unknown']}")
    print(f"STRETCHED: {s['stretched']}   VIOLATED: {s['violated']}   "
          f"AMBIGUOUS(单位口径分歧): {s['ambiguous']}   自述完成但越界: {s['self_report_conflicts']}")
    print()
    print(f"{'job':<22}{'SAT':>5}{'STR':>5}{'VIO':>5}{'AMB':>5}{'UNK':>5}")
    for job, c in sorted(s['by_job'].items()):
        print(f"{job:<22}{c.get(SAT,0):>5}{c.get(STR,0):>5}{c.get(VIO,0):>5}"
              f"{c.get(AMB,0):>5}{c.get(UNK,0):>5}")
    print()
    print('--- 明细（VIOLATED / STRETCHED / AMBIGUOUS / 自述冲突）---')
    for d in s['detail']:
        if d['status'] in (VIO, STR, AMB) or d['self_report_conflict']:
            flag = ' ⚑自述冲突' if d['self_report_conflict'] else ''
            print(f"  [{d['status']:9}] {d['job']} | {d['label']} 声明{d['declared']} "
                  f"实测{d['observed']} ({d['run']}){flag}")
            print(f"      证据: {d['evidence']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--jobs', default=DEFAULT_JOBS)
    ap.add_argument('--out', default=DEFAULT_OUT)
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--no-trajectory', action='store_true')
    a = ap.parse_args(argv)
    audits = audit(a.jobs, a.out, a.db, use_trajectory=not a.no_trajectory)
    s = summarize(audits)
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
    else:
        print_report(audits, s)
    return 0


if __name__ == '__main__':
    sys.exit(main())
