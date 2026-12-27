#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plan_adherence_audit.py — 计划遵守度审计器 (Plan Adherence Auditor)

══ 研究依据 (2026-12 arXiv 实证) ══

  [P1] Liu et al., "From Plan to Action: How Well Do Agents Follow the Plan?"
       arXiv:2604.12147 —— 首个大规模计划遵守度分析(16,991 条 SWE-agent 轨迹),
       提出三个过程指标:
         PPC (Plan Phase Compliance) —— 阶段覆盖: 走过的阶段 / 计划阶段总数
         POC (Plan Order Compliance)  —— 顺序: 被观测阶段的相对次序正确率
         PPF (Plan Phase Fidelity)    —— 保真: 每个阶段内行为的完成度
       关键结论:
         - 计划遵守率在更难 benchmark 上平均再降 13%
         - **没有计划**时 agent 退回训练期内化的工作流, 成功率下降
         - **一个次优的计划比完全没有计划更糟**
         - 给计划**加阶段**(与模型内化策略不一致时)会**降低**表现
         - **周期性重述计划**能减少违规并提升成功率
         - 违规主因: 微调范式/上下文窗口压力/数据污染/过拟合/短期奖励优化

  [P2] Hirzel et al., "Online Monitoring and Corrective Steering of Programming Agents"
       LIVEPLAN, arXiv:2608.06701 —— **判定与建议解耦**:
       确定性规则监控器负责「判」(不调 LLM, 不会幻觉出不存在的问题),
       只有判定命中才调 LLM 出「下一步怎么纠偏」的高层建议。
       收益: resolution rate 提升 up to 15.2% (平均 9.9%);
       阻塞类漂移 (Plan Violation / Action Oscillation) 从 55.63%→34.37% (Pro)
       和 40.27%→13.67% (Verified)。

  [P3] He et al., "Beyond Suspicious Steps: Ontological Trust in Long-Horizon Agents"
       arXiv:2608.17718, RGE —— 监控对象是**轨迹前缀与被授权任务的关系**,
       不是单步合法性。三个轴: Role / Goal / Evidence。
       LLM 只做「解析」, 状态更新/投影/告警全确定性 → 输出**可回放可审计**。
       9 个 step-local 指标里最好的只有 73.49% AUC, 熵指标接近随机
       → **单步信号不足以判定前缀级漂移**。

  [P4] Oota et al., "Do LLM Agents Execute the Plans They Declare?"
       arXiv:2609.38108 —— 「Plan Declaration–Execution Gap」:
       通用 Plan+ReAct 只有 **22–45%** 的轨迹保留了声明的规划结构;
       换成 pattern-specific executor(把计划结构写进**执行器**而非只写在 prompt 里)
       后成功率从 0.48→0.92 (ALFWorld) / 0.36→0.44 (SWE-bench Verified)。
       → 关键: **只把计划写在 prompt 里 = advisory, 执行引擎无强制机制**。

══ 本脚本落地到本机 ══

  计划声明面: ~/.hermes/cron/jobs.json 里每个 job 的 prompt (## 第N步: 标题)
  执行轨迹面: ~/.hermes/state.db 的 messages.tool_calls —— **真实工具调用序列**
               (不是 agent 自述的文字; 自述会骗人 —— 2026-12-27 规则怪谈那轮
                自述「8 章写完」但工具调用轨迹显示只到第 64 章)

  两者一比, 就能算出: 声明的 N 步, 实际用工具干了哪几步、顺序对不对、
  哪一步老是漏。漏步 = 慢性漂移, 是 LIVEPLAN「阻塞类漂移」的本地版本。

  判定全确定性(正则 + 字符串对齐, 零 LLM), 输出可回放。
  解析不出来时**报 UNKNOWN 而不是 0%** —— fail-open, 不谎报。

用法:
    python3 plan_adherence_audit.py                 # 全 fleet 审计
    python3 plan_adherence_audit.py --job <id>      # 单 job
    python3 plan_adherence_audit.py --json          # JSON
    python3 plan_adherence_audit.py --limit 200      # 最多看最近 N 轮 session
    python3 plan_adherence_audit.py --detail        # 逐轮明细
    python3 plan_adherence_audit.py --per-call      # 打印工具调用序列

退出码: 0=跑完; 2=输入不可用。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
JOBS_JSON = HERMES_HOME / "cron" / "jobs.json"
STATE_DB = HERMES_HOME / "state.db"

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{1,}")
STEP_HEADER_RE = re.compile(r"^\s{0,3}#{2,4}\s*第\s*(\d+)\s*步\s*[:：]?\s*(.+?)\s*$", re.M)
STEP_HEADER_EN_RE = re.compile(r"^\s{0,3}#{2,4}\s*Step\s*(\d+)\s*[:：.]?\s*(.+?)\s*$", re.M | re.I)
NUMBERED_RE = re.compile(r"^([ \t]{0,3})(\d{1,2})[.、)]\s+(\S.*)$", re.M)

STOPWORDS = {
    "的", "了", "和", "与", "在", "是", "要", "把", "被", "给", "对", "从", "到",
    "并", "及", "或", "这", "那", "个", "此", "该", "其", "之", "以", "为", "后",
    "前", "中", "上", "下", "里", "外", "时", "地", "得", "着", "过", "再", "做",
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "is",
    "be", "with", "step", "phase", "plan",
}

# ── 步骤 → 工具调用模式 映射表 ───────────────────────────────────────────────
# 核心知识: 从「步骤标题」推出「什么样的真实工具调用算做到了这一步」。
# ★ 匹配用**最长关键词优先**(specificity), 不是首个命中 —— 否则通用词
#   (如「写」)会抢走专用词的规则, 造成大面积假阴性。
TOOL_RULES: list[dict] = [
    # —— 专用规则 (关键词长, 优先命中) ——
    {
        "match": ["确定今天写哪几章", "确定写哪几章", "今天写哪几章", "写哪几章"],
        "tool_any": ["terminal", "read_file", "search_files"],
        "arg_any": [r"\bls\b", r"listdir", r"glob", r"chapters?/", r"第\d+章",
                    r"max", r"tail"],
    },
    {
        "match": ["写 8 章正文", "写几章", "写章正文", "写正文", "写 8 章"],
        "tool_any": ["write_file", "patch"],
        "arg_any": [r"chapters?/第\d+章", r"第\d+章\.txt"],
    },
    {
        "match": ["逐章回读核验", "回读核验", "逐章回读"],
        "tool_any": ["terminal", "read_file", "browser_exec", "browser_use"],
        "arg_any": [r"草稿箱", r"draft", r"预览", r"preview", r"逐章", r"回读"],
    },
    {
        "match": ["填章号", "填号", "填入章号"],
        "tool_any": ["browser_exec", "browser_use", "terminal"],
        "arg_any": [r"left-input", r"chapter_no", r"chapterNo", r"title.*input", r"fill"],
    },
    {
        "match": ["上传", "草稿箱", "存入平台"],
        "tool_any": ["terminal", "browser_exec", "browser_use", "tool_call"],
        "arg_any": [r"fanqie", r"draft", r"upload", r"草稿", r"番茄"],
    },
    {
        "match": ["审计", "硬门槛", "不许跳过"],
        "tool_any": ["terminal"],
        "arg_any": [r"audit", r"verify", r"校验", r"审计", r"check"],
    },
    {
        "match": ["清点现状", "清点", "现状", "盘点"],
        "tool_any": ["terminal", "read_file"],
        "arg_any": [r"\bls\b", r"listdir", r"find\b", r"glob", r"wc -l"],
    },
    {
        "match": ["读上下文", "不能跳"],
        "tool_any": ["read_file", "search_files", "terminal"],
        "arg_any": [r"chapters?/第\d+章", r"STORY_BIBLE", r"CHARACTERS\.md",
                    r"PLOT_POINTS\.md", r"ERRORS\.md", r"progress\.json"],
    },
    {
        "match": ["体检", "健康检查", "健康"],
        "tool_any": ["terminal"],
        "arg_any": [r"hermes", r"systemctl", r"curl", r"\bdf\b", r"\bfree\b",
                    r"journalctl", r"status"],
    },
    {
        "match": ["自动修剪", "修剪"],
        "tool_any": ["memory", "skill_manage", "terminal", "write_file", "patch"],
        "arg_any": [r"memory", r"remove", r"prune", r"trim", r"memories"],
    },
    {
        "match": ["重建向量索引", "重建", "向量索引", "索引"],
        "tool_any": ["terminal"],
        "arg_any": [r"index", r"rebuild", r"embed", r"vector", r"重建"],
    },
    {
        "match": ["修订过时事实", "修订", "下沉"],
        "tool_any": ["memory", "skill_manage", "patch", "write_file", "terminal"],
        "arg_any": [r"memory", r"skill_manage", r"patch", r"MEMORY", r"memories"],
    },
    {
        "match": ["用 web_extract", "web_extract", "深入 2-3 个关键页面", "深入"],
        "tool_any": ["web_extract"],
    },
    {
        "match": ["用 web_search", "web_search", "搜索该主题", "搜索"],
        "tool_any": ["web_search"],
    },
    {
        "match": ["commit", "push", "提交", "推送"],
        "tool_any": ["terminal"],
        "arg_any": [r"\bgit\b", r"commit", r"push"],
    },
    {
        "match": ["记录", "登记", "learning", "improve", "同步台账", "台账"],
        "tool_any": ["terminal", "memory", "skill_manage", "patch", "write_file"],
        "arg_any": [r"agent_core\.py", r"learning", r"improve", r"success",
                    r"failure", r"progress\.json", r"PLOT_POINTS\.md",
                    r"CHARACTERS\.md", r"ERRORS\.md"],
    },
    {
        "match": ["同步", "更新"],
        "tool_any": ["terminal", "patch", "write_file", "memory"],
        "arg_any": [r"progress\.json", r"PLOT_POINTS\.md", r"CHARACTERS\.md",
                    r"ERRORS\.md", r"agent_core\.py", r"memory"],
    },
    {
        "match": ["写", "write", "创建", "新建", "生成", "产出"],
        "tool_any": ["write_file", "patch"],
    },
    {
        "match": ["读", "读取", "查看", "读文件", "读一下"],
        "tool_any": ["read_file", "search_files"],
    },
    # —— 纯汇报类: 证据是「最后一条 assistant 消息」, 不用工具调用判定 ——
    {"match": ["汇报", "报告格式", "总结", "输出", "report", "交付"],
     "tool_any": [], "arg_any": [], "final_message": True},
]


# ── 数据结构 ────────────────────────────────────────────────────────────────


@dataclass
class Step:
    index: int
    title: str


@dataclass
class Rule:
    tool_any: tuple[str, ...] = ()
    arg_any: tuple[str, ...] = ()
    final_message: bool = False
    specificity: int = 0


@dataclass
class StepHit:
    index: int
    title: str
    status: str          # done | missed | partial
    hits: list[str] = field(default_factory=list)
    matched_calls: int = 0
    rule: str = ""


@dataclass
class RunAudit:
    job_id: str
    job_name: str
    session_id: str
    started_at: str
    tool_calls: int
    steps: list[StepHit] = field(default_factory=list)
    ppc: float = 0.0
    poc: float = 0.0
    ppf: float = 0.0
    end_reason: str = ""
    call_names: list[str] = field(default_factory=list)


# ── 工具函数 ────────────────────────────────────────────────────────────────


def tokens(text: str) -> set[str]:
    """CJK 单字 + bigram; 拉丁按单词。

    ★ 中文必须带 bigram: 只用单字会把「同步台账」切碎成无意义的字,
      只保留 len>1 又会把纯中文 token 全丢掉 (2026-12-21 三关反例的教训)。
    """
    low = text.lower()
    out: set[str] = set()
    for m in LATIN_WORD_RE.finditer(low):
        w = m.group(0)
        if w not in STOPWORDS:
            out.add(w)
    chars = CJK_RE.findall(low)
    for i in range(len(chars) - 1):
        out.add(chars[i] + chars[i + 1])
    out.update(chars)
    return out


def key_tokens(title: str) -> set[str]:
    return {t for t in tokens(title) if t not in STOPWORDS}


def parse_plan_steps(prompt: str) -> list[Step]:
    """从 prompt 抽声明的计划步骤。优先 `## 第N步:` 标题, 退到顶层有序列表。"""
    steps: list[Step] = []
    for rx in (STEP_HEADER_RE, STEP_HEADER_EN_RE):
        for m in rx.finditer(prompt):
            steps.append(Step(int(m.group(1)), m.group(2).strip()))
    if len(steps) >= 2:
        seen, uniq = set(), []
        for s in sorted(steps, key=lambda x: x.index):
            if s.index not in seen:
                seen.add(s.index)
                uniq.append(s)
        return uniq
    cand = [(int(m.group(2)), m.group(3).strip()) for m in NUMBERED_RE.finditer(prompt)]
    if len(cand) >= 3:
        nums = [n for n, _ in cand]
        if nums == list(range(nums[0], nums[0] + len(nums))):
            return [Step(i + 1, t) for i, (_, t) in enumerate(cand)]
    return []


def build_rules(steps: list[Step]) -> dict[int, Rule]:
    """给每个步骤配规则。**最长关键词优先** —— 通用词不能抢专用词。"""
    out: dict[int, Rule] = {}
    for s in steps:
        title_low = s.title.lower()
        best: tuple[int, dict] | None = None
        for r in TOOL_RULES:
            for kw in r["match"]:
                if kw.lower() in title_low and (best is None or len(kw) > best[0]):
                    best = (len(kw), r)
        if best is None:
            kt = key_tokens(s.title)
            kws = sorted((t for t in kt if len(t) >= 2), key=len, reverse=True)[:6]
            out[s.index] = Rule(arg_any=tuple(re.escape(k) for k in kws), specificity=0)
            continue
        r = best[1]
        out[s.index] = Rule(
            tool_any=tuple(r.get("tool_any", ())),
            arg_any=tuple(r.get("arg_any", ())),
            final_message=bool(r.get("final_message")),
            specificity=best[0],
        )
    return out


def load_jobs() -> list[dict]:
    if not JOBS_JSON.exists():
        return []
    try:
        data = json.loads(JOBS_JSON.read_text(encoding="utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return []
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    return [j for j in jobs if isinstance(j, dict)]


def job_name_to_id(jobs: list[dict]) -> dict[str, str]:
    return {j.get("name", ""): j.get("id", "") for j in jobs if j.get("name")}


def fetch_sessions(con: sqlite3.Connection, limit: int | None) -> list[tuple]:
    q = ("select id, started_at, coalesce(title,''), coalesce(end_reason,''), "
         "coalesce(tool_call_count,0) from sessions where source='cron' "
         "and title is not null order by started_at desc")
    if limit:
        q += f" limit {int(limit)}"
    return list(con.execute(q))


def fetch_calls(con: sqlite3.Connection, session_id: str) -> list[tuple[str, str]]:
    """取该 session 的真实工具调用序列: [(tool_name, arguments_text), ...]。

    ★ arguments 必须 json.loads 一次: state.db 里存的是 **JSON 字符串**,
      其中非 ASCII 被转义成 \\uXXXX (如 chapters/\\u7b2c57\\u7ae0.txt)。
      不解码的话正则 `第[0-9]+章` 永远匹配不上 → 全量假阴性。
      (2026-12-28 实测踩到)
    """
    rows = con.execute(
        "select tool_calls from messages where session_id=? and tool_calls is not null "
        "order by id", (session_id,)
    ).fetchall()
    calls: list[tuple[str, str]] = []
    for (tc,) in rows:
        try:
            data = json.loads(tc)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict):
            items = data.get("function_calls", [])
        elif isinstance(data, list):
            items = data
        else:
            items = []
        for c in items:
            if not isinstance(c, dict):
                continue
            fn = c.get("function") or {}
            name = fn.get("name") or c.get("name") or ""
            raw_args = fn.get("arguments")
            if raw_args is None:
                raw_args = c.get("arguments")
            args = ""
            if isinstance(raw_args, dict):
                args = json.dumps(raw_args, ensure_ascii=False)
            elif isinstance(raw_args, str):
                # ★ arguments 本身是一个 JSON 字符串, 需要 json.loads 一次才能拿到
                #   真正的字段; 里面的非 ASCII 会被转义成 \\uXXXX
                #   (chapters/\u7b2c57\u7ae0.txt → 不解码正则永远匹配不上)
                try:
                    decoded = json.loads(raw_args)
                    args = (json.dumps(decoded, ensure_ascii=False)
                            if not isinstance(decoded, str) else decoded)
                except Exception:  # noqa: BLE001
                    args = raw_args
            elif raw_args is not None:
                args = str(raw_args)
            calls.append((name, args))
    return calls


def fetch_final_message(con: sqlite3.Connection, session_id: str) -> str:
    """取该 session 最后一条 assistant 消息 —— 汇报类步骤的证据。"""
    row = con.execute(
        "select content from messages where session_id=? and role='assistant' "
        "and content is not null and length(content)>0 order by id desc limit 1",
        (session_id,),
    ).fetchone()
    return (row[0] if row else "") or ""


_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def normalize_args(text: str) -> str:
    """把文本里的 \\uXXXX 转义还原成真实字符。

    state.db 里的 arguments 是 JSON 字符串, 其中非 ASCII 被转义成 \\uXXXX
    (chapters/\\u7b2c57\\u7ae0.txt)。fetch_calls 已经解过一次,
    但判定层再兜一层, 保证任何调用方传进来的形态都能匹配上
    (2026-12-28 负控实测抓到: 转义形态下「写 8 章正文」matched=0)。
    """
    if "\\u" not in text:
        return text
    try:
        return _ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    except Exception:  # noqa: BLE001
        return text


def _matches(rule: Rule, name: str, args: str) -> bool:
    if rule.final_message:
        return False
    if rule.tool_any and name not in rule.tool_any:
        return False
    if rule.arg_any:
        hay = normalize_args(args)
        if not any(re.search(p, hay, re.I) for p in rule.arg_any):
            return False
    if not rule.tool_any and not rule.arg_any:
        return False
    return True


def audit_run(steps: list[Step], rules: dict[int, Rule],
              calls: list[tuple[str, str]], final_msg: str) -> list[StepHit]:
    """判定每个计划步骤是否被执行。

    ★ 关键设计决定: **匹配范围是整条轨迹, 不是切片窗口**。
      原因: 真实执行里计划步骤是**交错**的 —— 写第57章 → 审计 → 写第58章 → 审计…
      论文里的 Langutory 假设严格串行, 直接套会严重低估
      (2026-12-28 实测: 窗口切片把「写8章」判成只做了 1 次, 实际写了 9 章)。
      正确口径:
        - 覆盖 (PPC): 该步骤在轨迹里**至少出现过一次**满足其证据模式的动作
        - 顺序 (POC): 用各步骤**首次命中位置**排序, 看是否单调递增
        - 保真 (PPF): 命���次数 >= 2 的步骤占比(只做一次 = 弱完成)

    拿不到规则 → 标 unknown, **不计入分母**(fail-open, 不谎报)。
    """
    if not steps:
        return []
    hits: list[StepHit] = []
    if not calls and not final_msg.strip():
        for s in steps:
            r = rules.get(s.index) or Rule()
            hits.append(StepHit(s.index, s.title,
                                "unknown" if r.specificity == 0 else "missed",
                                rule="no-calls"))
        return hits

    for s in steps:
        r = rules.get(s.index) or Rule()
        if r.final_message:
            has = bool(final_msg.strip())
            hits.append(StepHit(s.index, s.title, "done" if has else "missed",
                                hits=["final_message"] if has else [],
                                rule="final-message"))
            continue
        if r.specificity == 0:
            # 没有可用规则 → 标 unknown, 排除出分母
            hits.append(StepHit(s.index, s.title, "unknown", rule="no-rule"))
            continue
        n_match = 0
        ev: list[str] = []
        first = -1
        for i, (name, args) in enumerate(calls):
            if _matches(r, name, args):
                if first < 0:
                    first = i
                n_match += 1
                if len(ev) < 3:
                    ev.append(name)
        if n_match == 0:
            hits.append(StepHit(s.index, s.title, "missed", rule="no-match"))
        else:
            hits.append(StepHit(s.index, s.title, "done", hits=ev,
                                matched_calls=n_match, rule="matched"))
    return hits


def compute_metrics(hits: list[StepHit]) -> tuple[float, float, float]:
    """PPC / POC / PPF (arXiv:2604.12147 口径的本地落地)。

    ★ unknown 的步骤**排除出分母** —— 否则「没有规则可判」会被算成「没做」,
      制造假阴性 (2026-12-28 实测踩到: 初版 PPC=0.00, 实际那轮写了 9 章)。
    """
    scored = [h for h in hits if h.status != "unknown"]
    n = len(scored)
    if n == 0:
        return (0.0, 0.0, 0.0)
    done = [h for h in scored if h.status == "done"]
    ppc = len(done) / n

    observed = [h.index for h in scored if h.status in ("done", "partial")]
    if len(observed) < 2:
        poc = 1.0 if len(observed) == 1 else 0.0
    else:
        order_ok = sum(1 for a, b in zip(observed, observed[1:]) if a < b)
        poc = order_ok / (len(observed) - 1)

    ppf = 0.0
    if done:
        strong = sum(1 for h in done if h.matched_calls >= 2)
        ppf = strong / len(done)
    return (ppc, poc, ppf)


# ── 主流程 ──────────────────────────────────────────────────────────────────


def main() -> int:
    ap = argparse.ArgumentParser(description="计划遵守度审计器 (轨迹级)")
    ap.add_argument("--job", default=None, help="只审计指定 job id")
    ap.add_argument("--limit", type=int, default=400, help="最多看最近 N 轮 session")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--per-call", action="store_true", help="打印工具调用序列")
    args = ap.parse_args()

    if not STATE_DB.exists():
        print(f"[!] 找不到 {STATE_DB}", file=sys.stderr)
        return 2
    jobs = load_jobs()
    if not jobs:
        print("[!] jobs.json 不可用", file=sys.stderr)
        return 2

    name2id = job_name_to_id(jobs)
    by_id = {j.get("id"): j for j in jobs}

    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    rows = fetch_sessions(con, args.limit)
    if args.job:
        rows = [r for r in rows
                if name2id.get(r[2].split(" · ")[0].strip()) == args.job]
    if not rows:
        print("[!] 没有匹配到 session —— 无法判定 (UNKNOWN), 不是 0%", file=sys.stderr)
        return 0

    per_job: dict[str, list[RunAudit]] = {}
    for sid, started, title, end_reason, tc_count in rows:
        jname = title.split(" · ")[0].strip()
        jid = name2id.get(jname)
        if jid is None:
            continue
        job = by_id.get(jid) or {}
        steps = parse_plan_steps(job.get("prompt") or "")
        if not steps:
            continue
        rules = build_rules(steps)
        calls = fetch_calls(con, sid)
        final_msg = fetch_final_message(con, sid)
        hits = audit_run(steps, rules, calls, final_msg)
        ppc, poc, ppf = compute_metrics(hits)
        ra = RunAudit(
            job_id=jid, job_name=jname, session_id=sid,
            started_at=str(started), tool_calls=len(calls),
            steps=hits, ppc=ppc, poc=poc, ppf=ppf, end_reason=end_reason,
            call_names=[c[0] for c in calls],
        )
        per_job.setdefault(jid, []).append(ra)
        if args.per_call:
            print(f"\n--- {jname} {sid[:26]} ({len(calls)} calls) ---")
            for i, (nm, ar) in enumerate(calls):
                print(f"  {i:>3} {nm:<16} {ar[:110]}")

    if not per_job:
        print("[!] 有 session 但都解析不出计划步骤 —— UNKNOWN", file=sys.stderr)
        return 0

    summary = {}
    for jid, runs in per_job.items():
        n = len(runs)
        avg = lambda f: sum(f(r) for r in runs) / n  # noqa: E731
        nsteps = max(len(r.steps) for r in runs)
        chronic = []
        for i in range(nsteps):
            titles = {r.steps[i].title for r in runs if i < len(r.steps)}
            missed = sum(1 for r in runs
                         if i < len(r.steps) and r.steps[i].status == "missed")
            partial = sum(1 for r in runs
                          if i < len(r.steps) and r.steps[i].status == "partial")
            if missed:
                chronic.append({
                    "step": i + 1,
                    "title": sorted(titles)[0] if titles else "",
                    "miss_rate": round(missed / n, 3),
                    "partial_rate": round(partial / n, 3),
                    "n": n,
                })
        summary[jid] = {
            "job_name": runs[0].job_name,
            "runs": n,
            "avg_ppc": round(avg(lambda r: r.ppc), 3),
            "avg_poc": round(avg(lambda r: r.poc), 3),
            "avg_ppf": round(avg(lambda r: r.ppf), 3),
            "avg_calls": round(avg(lambda r: float(r.tool_calls)), 1),
            "chronic_miss": sorted(chronic, key=lambda c: -c["miss_rate"])[:6],
        }

    if args.json:
        print(json.dumps({
            "status": "ok",
            "summary": summary,
            "detail": {j: [asdict(r) for r in rs] for j, rs in per_job.items()},
        }, ensure_ascii=False, indent=2))
        return 0

    L = []
    L.append("=" * 78)
    L.append("计划遵守度审计 (Plan Adherence Audit) — 轨迹级, 证据=真实工具调用")
    L.append("=" * 78)
    L.append(f"{'job':<14} {'name':<20} {'轮数':>4} {'PPC':>6} {'POC':>6} {'PPF':>6} {'均调用':>7}")
    L.append("-" * 78)
    for jid, s in sorted(summary.items(), key=lambda kv: kv[1]["avg_ppc"]):
        L.append(f"{jid:<14} {s['job_name'][:18]:<20} {s['runs']:>4} {s['avg_ppc']:>6.2f} "
                 f"{s['avg_poc']:>6.2f} {s['avg_ppf']:>6.2f} {s['avg_calls']:>7.1f}")
    L.append("")
    L.append("慢性漏步 (被声明但多轮没真做):")
    hit = False
    for jid, s in summary.items():
        if not s["chronic_miss"]:
            continue
        hit = True
        L.append(f"  [{jid}] {s['job_name']}")
        for c in s["chronic_miss"]:
            L.append(f"     第{c['step']}步 {c['title'][:36]:<38} 未做 {c['miss_rate']:.0%}"
                     f"  半做 {c['partial_rate']:.0%}  (n={c['n']})")
    if not hit:
        L.append("  (无)")
    L.append("")
    L.append("口径: PPC=阶段覆盖 POC=顺序 PPF=保真(多次动作); 证据是 state.db 里的真实工具调用。")
    L.append("     判定全确定性零 LLM —— 照 LIVEPLAN『判定与建议解耦』。")
    print("\n".join(L))

    if args.detail:
        for jid, runs in per_job.items():
            print(f"\n--- {jid} {runs[0].job_name} 逐轮 ---")
            for r in sorted(runs, key=lambda x: x.started_at):
                tags = " ".join(f"{h.index}:{h.status[:4]}" for h in r.steps)
                print(f"  {r.started_at:<20} calls={r.tool_calls:<4} PPC={r.ppc:.2f} "
                      f"POC={r.poc:.2f} PPF={r.ppf:.2f}  {tags}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
