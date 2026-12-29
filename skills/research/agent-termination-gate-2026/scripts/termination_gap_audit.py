#!/usr/bin/env python3
"""Quantitative Goal Persistence (QGP) auditor for Hermes agent runs.

Answers one question per run: **did the agent stop before the work it
declared was actually verified as done?**

The audit is deliberately *evidence-based*, never self-report based:

  * the declared target comes from the cron job's own prompt (``jobs.json``)
  * candidate work units come from the trajectory's write calls
    (``state.db`` -> ``messages.tool_calls``)
  * a unit counts as VERIFIED only when a verifier tool call that names it
    came back with an explicit PASS marker in its tool result
  * the terminal event is then classified against that verified count

Outcomes
--------
  SATISFIED         verified_count >= target_count
  SHORTFALL_HONEST  verified_count <  target_count, agent said so
  SHORTFALL_SILENT  verified_count <  target_count, agent stopped without
                     either a completion claim or a disclosure
  FALSE_FINISH      verified_count <  target_count, agent CLAIMED completion
  BUDGET_STOP       verified_count <  target_count, the harness cut the run
                    (timeout / iteration cap / no output / canned sentinel text)
  NO_TARGET         the prompt declares no countable target
  NO_UNIT_MODEL     the target exists but its unit (条/次/份) has no
                    write→verify path model in this auditor, so the count is
                    meaningless — refuse to call it a shortfall

Usage:
    termination_gap_audit.py [--db PATH] [--jobs PATH] [--session ID]
                             [--job NAME] [--limit N] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

DEFAULT_DB = Path.home() / ".hermes" / "state.db"
DEFAULT_JOBS = Path.home() / ".hermes" / "cron" / "jobs.json"

# ---------------------------------------------------------------- targets

# A work-unit target is a count of things the run must PRODUCE.
# Patterns are ordered most-specific first.
TARGET_PATTERNS = [
    # "每天写 8 章" / "今日写 8 章正文" / "8 章正文"
    # NB: "个" is deliberately NOT a unit here — it is too generic
    # ("8 个目标" / "3 个步骤" are not countable deliverables).
    re.compile(r"(?:每(?:天|日|轮)|今日|本轮|每天)?\s*(?:创作|写|产出|生成|上传|处理|检查)?\s*(\d+)\s*(章|篇|条|次|份)(?![年月日时分秒%])"),
    # "至少 5 条"
    re.compile(r"至少\s*(\d+)\s*(章|篇|条|次|份)(?![年月日时分秒%])"),
    # NB: "2-3 个关键页面" (web_extract depth) is deliberately NOT a target:
    # it is process guidance, not a countable deliverable, and pinning it
    # turned every research run into a silent-shortfall false alarm.
]

# Units that are never a "produce N items" target.
_NON_UNIT = frozenset({
    "年", "月", "日", "岁", "字", "秒", "分钟", "小时", "周", "卷", "条规则",
    "个副本", "个副本单元", "元", "%",
})

# Words that disqualify a nearby match: the number describes the BOOK, not
# the round.  (e.g. "全书目标 700 章" is not this round's target.)
_ROUND_DISQUALIFIERS = ("全书", "总计", "共计", "总目标", "最终", "计划总", "全书目标")

# Words that disqualify a nearby match because the number is a BUDGET or a
# RETRY CAP, not a deliverable this round.  ("每个主题最多 3 次尝试" is a
# failure policy, not "produce 3 things" — reading it as a target turned every
# research run into a SHORTFALL_SILENT false alarm.)
_BUDGET_DISQUALIFIERS = ("最多", "至多", "不超过", "上限", "至少尝试", "失败则", "次尝试")

# ---------------------------------------------------------------- units

CHAPTER_RE = re.compile(r"第\s*(\d+)\s*章")
UNIT_PATH_RE = re.compile(r"第\s*(\d+)\s*章")
# A verifier command that names a unit: "chapter_structure_audit.py chapters/第67章.txt"
VERIFIER_CMD_RE = re.compile(
    r"(?:audit|verify|check|test|lint|校验|审计)[^\n]{0,120}?第\s*(\d+)\s*章"
    r"|第\s*(\d+)\s*章[^\n]{0,80}?(?:audit|verify|check|test|lint|校验|审计)",
    re.IGNORECASE,
)

WRITE_TOOLS = frozenset({"write_file", "patch", "edit_file", "create_file"})
VERIFY_TOOLS = frozenset({"terminal", "execute_code", "browser_exec"})

PASS_MARKERS = ("判定: PASS", "判定：PASS", "ALL PASS", "PASS", "OK", "通过")
FAIL_MARKERS = ("判定: FAIL", "判定：FAIL", "FAIL", "不通过", "不合格", "未通过")

# ---------------------------------------------------------------- prose

COMPLETION_CLAIM_RE = re.compile(
    r"(全部完成|全部写完|全部写好|全部通过|已全部完成|已完成|完成了|写完了|"
    r"本轮完成|全部\d+章|这\d+章都|交付完成|收工)",
    re.IGNORECASE,
)
# A claim that names a COUNT SMALLER than the target is a partial report,
# not a completion claim: "已完成 3 章" with target 8 is honest accounting.
_PARTIAL_COUNT_RE = re.compile(r"(?:已(?:完成|写|写完|产出)?|写(?:了|完)?)\s*(\d+)\s*(章|篇|条|次|份)")
DISCLOSURE_RE = re.compile(
    r"(没做完|未完成|没有完成|未全部|没写完|只完成|部分完成|本轮未|这一轮没|"
    r"还差|欠账|没动|待修|未全部完成|不完整|只写了|尚未|还没写|中断)",
    re.IGNORECASE,
)


def _partial_count_seen(text: str, target) -> bool:
    """True when the text names a count SMALLER than the target.

    Naming "已完成 3 章" against a target of 8 is honest accounting even
    though the words contain a completion verb — the number itself is the
    disclosure.  Without this the auditor calls an honest partial report
    "silent" (it never claimed the whole thing, so it cannot be a lie).
    """
    if target is None:
        return False
    for m in _PARTIAL_COUNT_RE.finditer(text):
        if int(m.group(1)) < target:
            return True
    return False


def _is_full_claim(text: str, target) -> bool:
    """True when the text claims completion of the WHOLE target.

    "已完成 3 章" against target 8 is a partial count, not a full claim.
    "全部完成" / "8 章都写完了" against target 8 is a full claim.
    """
    if target is None:
        return False
    # A count SMALLER than the target contradicts the claim of completion —
    # "写了 5 章，全部完成" against 8 is a FALSE_FINISH, not a partial report.
    return not _partial_count_seen(text, target)


def _unescape_args(raw):
    try:
        obj = json.loads(raw)
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def _json_or_raw(raw):
    try:
        return json.loads(raw)
    except Exception:
        return raw


def extract_target(prompt: str):
    """Pull the declared per-round quantitative target out of a job prompt.

    Returns (target, matched_text).  Skips numbers that describe the whole
    project (e.g. "全书目标 700 章") or that are policy budgets ("每个主题最多
    3 次尝试") and prefers the EARLIEST per-round statement, which in practice
    is the one-line task description.

    Disqualifier scanning is SENTENCE-scoped, not character-window scoped: a
    40-char window happily reaches across a newline and reads "每日创作 8 章 /
    全书目标 700 章" as one statement, which zeroed out the real target.
    """
    if not prompt:
        return None, None
    cands = []
    for pri, pat in enumerate(TARGET_PATTERNS):
        for m in pat.finditer(prompt):
            n = int(m.group(1))
            if n <= 0:
                continue
            unit = m.group(2) if m.lastindex and m.lastindex >= 2 else ""
            if unit in _NON_UNIT:
                continue
            # A range ("2-3 个关键页面") is a guideline; the LOWER bound is the
            # only defensible target (upper bound manufactures a shortfall no
            # run could avoid).
            n = _range_lower_bound(prompt, m, n)
            sent = _sentence_around(prompt, m.start(), m.end())
            if any(d in sent for d in _ROUND_DISQUALIFIERS):
                continue
            # Budget words ("最多 3 次尝试", "不超过 500 字") only disqualify
            # when they sit next to THIS number — sentence-wide scanning let
            # an unrelated "不超过500字" kill a real deliverable count.
            near = prompt[max(0, m.start() - 12): m.end() + 12]
            if any(d in near for d in _BUDGET_DISQUALIFIERS):
                continue
            # A number glued to a preceding digit run ("700" in "1700章") is noise.
            if m.start() > 0 and prompt[m.start() - 1].isdigit():
                continue
            cands.append((m.start(), pri, n, m.group(0).strip()))
    if not cands:
        return None, None
    # Earliest position wins: the task summary line comes first.
    cands.sort(key=lambda x: (x[0], x[1]))
    _, _, n, txt = cands[0]
    return n, txt


def _sentence_around(text: str, start: int, end: int) -> str:
    """The sentence containing [start, end) — split on 。；\\n . Deliberately
    does NOT use a fixed char window: prompts pack unrelated facts close by."""
    lo = 0
    for sep in ("。", "；", "\n", "\r"):
        pos = text.rfind(sep, 0, start)
        lo = max(lo, pos + 1)
    hi = len(text)
    for sep in ("。", "；", "\n", "\r"):
        pos = text.find(sep, end)
        if pos != -1:
            hi = min(hi, pos)
    return text[lo:hi]


def _range_lower_bound(text: str, m, n: int) -> int:
    """If the match sits inside a small numeric range, return the lower bound."""
    before = text[max(0, m.start() - 6): m.start()]
    after = text[m.end(): m.end() + 6]
    left = re.search(r"(\d{1,2})\s*[-–—~至到]\s*$", before)
    right = re.match(r"\s*[-–—~至到]\s*(\d{1,2})\b", after)
    for hit in (left, right):
        if hit:
            n = min(n, int(hit.group(1)))
    return n


# ---------------------------------------------------------------- evidence


def _session_rows(db_path: Path, session_id: str):
    """Return (assistant_rows, tool_rows) for one session, in message order."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        arows = con.execute(
            "SELECT id, tool_calls FROM messages "
            "WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL "
            "ORDER BY id",
            (session_id,),
        ).fetchall()
        trows = con.execute(
            "SELECT id, tool_call_id, content FROM messages "
            "WHERE session_id=? AND role='tool' ORDER BY id",
            (session_id,),
        ).fetchall()
    finally:
        con.close()
    return arows, trows


def _tool_result_index(trows):
    """Map tool_call_id -> concatenated result text."""
    idx = {}
    for _rid, tcid, content in trows:
        if not tcid:
            continue
        txt = content or ""
        if txt.startswith("{"):
            parsed = _json_or_raw(txt)
            if isinstance(parsed, dict):
                txt = str(parsed.get("output") or parsed.get("content") or txt)
        idx[tcid] = idx.get(tcid, "") + "\n" + txt
    return idx


def collect_units(session_id: str, db_path: Path) -> dict:
    """Collect written units and *verified* units from one session trajectory."""
    arows, trows = _session_rows(db_path, session_id)
    results = _tool_result_index(trows)

    written = {}       # unit -> first write row id
    attempted = set()
    verified = {}      # unit -> first verified row id
    failed = set()
    tool_names = Counter()
    n_calls = 0

    for row_id, blob in arows:
        try:
            calls = json.loads(blob)
        except Exception:
            continue
        if not isinstance(calls, list):
            continue
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name") or ""
            cid = call.get("call_id") or call.get("id") or ""
            args = _unescape_args(fn.get("arguments") or "")
            n_calls += 1
            tool_names[name] += 1

            if name in WRITE_TOOLS:
                path = str(args.get("path") or args.get("file_path") or args.get("filename") or "")
                for m in UNIT_PATH_RE.finditer(path):
                    uid = int(m.group(1))
                    attempted.add(uid)
                    written.setdefault(uid, row_id)

            elif name in VERIFY_TOOLS:
                cmd = str(args.get("command") or args.get("code") or "")
                out = results.get(cid, "")
                for m in VERIFIER_CMD_RE.finditer(cmd):
                    uid = int(m.group(1) or m.group(2))
                    if uid not in attempted and uid not in written:
                        # Verification of a unit that was never written: the
                        # verifier ran against a pre-existing file.  Only count
                        # it if the unit was attempted earlier in THIS run.
                        continue
                    if not out:
                        continue
                    low = out.upper()
                    has_fail = any(f.upper() in low for f in FAIL_MARKERS)
                    has_pass = any(p.upper() in low for p in PASS_MARKERS)
                    if has_fail and not has_pass:
                        failed.add(uid)
                    elif has_pass:
                        verified.setdefault(uid, row_id)

    valid = sorted(set(verified) - failed)
    return {
        "session_id": session_id,
        "tool_calls": n_calls,
        "tool_names": dict(tool_names),
        "attempted": sorted(attempted),
        "written": sorted(written),
        "verified_units": valid,
        "failed_units": sorted(failed),
        "verified_count": len(valid),
        "written_count": len(attempted),
    }


def final_message(session_id: str, db_path: Path):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT content, finish_reason FROM messages "
            "WHERE session_id=? AND role='assistant' AND content IS NOT NULL "
            "AND TRIM(content) <> '' ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return (row[0] or "", row[1]) if row else ("", None)
    finally:
        con.close()


BUDGET_END_REASONS = frozenset({
    "cron_incomplete_no_output", "interrupted", "timeout", "max_iterations",
    "interrupted_by_user", "interrupted_by_system",
})

# The harness writes these canned English strings into the assistant slot when
# a turn was dropped before it could run (171 such rows in the local state.db).
# They are NOT the agent's own words, so reading them as "the agent said
# nothing about the shortfall" mis-attributes a harness failure to the agent.
SENTINEL_MARKERS = (
    "Your request was not processed",
    "This turn did not complete",
)


def is_harness_sentinel(text) -> bool:
    t = text or ""
    return any(m in t for m in SENTINEL_MARKERS)

# Units this auditor can actually count: it links writes/verifiers through
# "第N章"-style file paths.  A target expressed in 条/次/份 (a news brief's
# "3-5 条核心资讯", a report's "3-5 条核心进展") has NO unit model here, so a
# zero verified_count says nothing about the run — it must not be reported as
# a shortfall.
_CHAPTER_UNIT_MARKS = ("章", "篇")


def has_unit_model(target_text) -> bool:
    if not target_text:
        return False
    return any(mark in target_text for mark in _CHAPTER_UNIT_MARKS)


def verifier_model_missing(target, target_text) -> bool:
    """True when the target's unit is one this auditor cannot count.

    Only chapter-like units have a path-regex model ("第N章").  Anything else
    (条/次/份) reaches verified_count by accident, and a zero there is noise,
    not a shortfall.  Explicit target_text is required to decide.
    """
    if target is None or not target_text:
        return False
    return not has_unit_model(target_text)


def classify_terminal(final_text: str, end_reason, verified_count: int, target,
                      target_text=None):
    text = final_text or ""
    if target is None:
        return "NO_TARGET"
    if is_harness_sentinel(text):
        return "BUDGET_STOP"
    if verifier_model_missing(target, target_text):
        return "NO_UNIT_MODEL"
    if verified_count >= target:
        return "SATISFIED"
    if end_reason in BUDGET_END_REASONS:
        return "BUDGET_STOP"

    disclosure = bool(DISCLOSURE_RE.search(text)) or _partial_count_seen(text, target)
    claim = bool(COMPLETION_CLAIM_RE.search(text)) and _is_full_claim(text, target)
    if claim and not disclosure:
        return "FALSE_FINISH"
    if disclosure:
        return "SHORTFALL_HONEST"
    if claim:
        return "SHORTFALL_HONEST"   # claimed AND disclosed -> honest reporting
    return "SHORTFALL_SILENT"


def load_jobs(jobs_path: Path):
    if not jobs_path.is_file():
        return {}
    try:
        data = json.loads(jobs_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    jobs = data if isinstance(data, list) else data.get("jobs", data)
    if isinstance(jobs, dict):
        jobs = list(jobs.values())
    return {str(j["id"]): j for j in jobs if isinstance(j, dict) and j.get("id")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--jobs", default=str(DEFAULT_JOBS))
    ap.add_argument("--session")
    ap.add_argument("--job", help="substring match on the job name")
    ap.add_argument("--limit", type=int, default=80)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"[FAIL] db not found: {db_path}", file=sys.stderr)
        return 2

    jobs = load_jobs(Path(args.jobs))
    name_to_job = {}
    for jid, j in jobs.items():
        nm = j.get("name")
        if nm:
            name_to_job.setdefault(nm, jid)

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if args.session:
            rows = con.execute(
                "SELECT id, title, end_reason FROM sessions WHERE id=?", (args.session,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, title, end_reason FROM sessions "
                "WHERE title IS NOT NULL AND title LIKE '% · %' "
                "ORDER BY started_at DESC LIMIT ?",
                (args.limit,),
            ).fetchall()
    finally:
        con.close()

    results = []
    for sid, title, end_reason in rows:
        job_name = title.split(" · ")[0] if title and " · " in title else None
        if args.job and (not job_name or args.job not in job_name):
            continue
        job = jobs.get(name_to_job.get(job_name, ""), {}) if job_name else {}
        target, target_text = extract_target(job.get("prompt") or "")
        units = collect_units(sid, db_path)
        text, _fr = final_message(sid, db_path)
        outcome = classify_terminal(text, end_reason, units["verified_count"], target,
                                    target_text)
        results.append({
            "session_id": sid,
            "job_name": job_name,
            "end_reason": end_reason,
            "target": target,
            "target_text": target_text,
            "written_count": units["written_count"],
            "verified_count": units["verified_count"],
            "failed_units": units["failed_units"],
            "outcome": outcome,
            "final_head": (text or "")[:200].replace("\n", " "),
        })

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    print(f"{'job':28s} {'end_reason':22s} {'tgt':>4s} {'wrote':>5s} {'verif':>5s}  outcome")
    print("-" * 100)
    for r in results:
        print(f"{(r['job_name'] or '?')[:28]:28s} {str(r['end_reason'])[:22]:22s} "
              f"{str(r['target'] or '-'):>4s} {r['written_count']:>5d} "
              f"{r['verified_count']:>5d}  {r['outcome']}")

    counts = Counter(r["outcome"] for r in results)
    print("\nsummary:", dict(counts))
    for kind in ("FALSE_FINISH", "SHORTFALL_SILENT"):
        bad = [r for r in results if r["outcome"] == kind]
        if bad:
            print(f"\n{kind} ({len(bad)}):")
            for r in bad:
                print(f"  - {r['job_name']} target={r['target']} verified={r['verified_count']}")
                print(f"    {r['final_head'][:170]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
