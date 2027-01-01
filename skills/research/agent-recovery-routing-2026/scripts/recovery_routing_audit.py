#!/usr/bin/env python3
"""Recovery-action routing audit for Hermes tool-level failures.

Measures the blank plane (arXiv:2612.09291 "Trace Triage" recovery taxonomy):
after a tool call FAILS, does the agent ROUTE to a different recovery action
depending on the kind of failure -- or does it apply one uniform strategy?

Six actions (Trace Triage Table 1):
  LOCAL_REPAIR  - edit one localized thing
  RETRY         - resample / repeat the same call
  REPLAN        - change strategy
  RETRIEVE_MORE - gather more evidence
  TOOL_FIX      - fix the tool invocation itself
  ESCALATE      - stop and hand back to a human

Evidence plane: ~/.hermes/state.db messages (assistant tool_calls + tool results).
NOT agent self-report, NOT cron product markdown.

HONEST DENOMINATOR -- the single most important thing this script gets right:

A tool failure is only a ROUTING DECISION if the agent then made ANOTHER tool
call. If the failure was the last event of the turn (the turn was truncated,
the session ended, the cron job emitted [SILENT]), the agent never chose a
recovery action at all. Conflating those two states inflates ESCALATE to ~52%
and produces a confident, meaningless number.

So the audit reports TWO populations:
  A. routing decisions  -- failure followed by another tool call (denominator
     for the taxonomy). ESCALATE is impossible here by construction.
  B. terminal failures  -- failure with no further tool call. Broken down by
     WHY the turn ended, because "no routing happened" and "the agent chose
     to stop" are different facts.

Failure kinds are separated before routing is measured, because the paper's
whole point is that a uniform recovery strategy is wasteful:
  TRANSIENT     - the failure might not repeat (timeout, overload, rate limit)
  DETERMINISTIC - every retry hits the same wall (not found, bad args, blocked)
  INTERRUPTED   - the turn was cut short by an external event
  UNCLASSIFIED  - the error text carries no signal

tool_name is resolved by 3-stage linkage (assistant.tool_calls[].call_id ->
messages.tool_call_id -> function.name) because the tool_name column is NULL
on many rows.

--------------------------------------------------------------------------
FIX LOG (2027-01-01, revision 2) -- three real bugs found by cross-checking
the first version's numbers against raw state.db rows. The v1 output looked
clean and authoritative; it was wrong in three ways.

  BUG 1 (duplicate evidence): state.db contains DUPLICATE tool rows -- 2,180
    tool_call_ids carry 2-3 rows each (2,551 extra rows, id gaps of 2 dominate).
    v1 counted every row, so the same failure was counted 2-3x. This
    inflates the denominator and can double-count one event into two
    different routing buckets. Fix: dedupe by tool_call_id, keeping the
    FIRST row (earliest id) for that call id.

  BUG 2 (prev-call approximation): v1 recovered the failing call's name/args
    by scanning BACK for the nearest assistant row and taking cands[0].
    13.3% of assistant rows issue MULTIPLE tool calls (4,850 of 36,492), so
    cands[0] is frequently the wrong sibling. Measured mismatch against
    exact call_id linkage: 5,256 rows (12.6%). Fix: use the tool row's own
    tool_call_id -> assistant tool_calls[].call_id map. That linkage is
    100% resolvable (41,768/41,768).

  BUG 3 (error text was the JSON envelope): v1's parse_tool_result, on the
    branch `exit_code != 0`, returned the ENTIRE JSON blob as the error
    text. The real error message lives in the `output` field. Because the
    JSON envelope contains none of the failure keywords, 1,819 of 1,930
    (94%) of these failures were classified UNCLASSIFIED -- which is why v1
    reported 79% UNCLASSIFIED. Fix: extract the `output` (or `error`) field
    and classify on that.

  BUG 4 (exit_code_meaning ignored): Hermes records the REASON for a
    non-zero exit in a dedicated `exit_code_meaning` field. For 1,334 tool
    rows the `output` AND `error` are both empty, so the only text
    available is `exit_code_meaning` ("Command terminated by signal 15:
    SIGTERM", "Operation timed out", ...). v2 read `output`/`error` only,
    so 1,297 of these had EMPTY error text -> UNCLASSIFIED. Fix: read
    `exit_code_meaning` too.

  BUG 5 (false positives -- "not an error"): Hermes explicitly annotates
    non-failures as `exit_code_meaning: "No matches found (not an error)"`
    / "Files differ (expected, not an error)" / "Non-zero exit (often
    normal ...)". 51 such rows were counted as tool FAILURES and dragged
    the routing statistics. Fix: treat an `exit_code_meaning` that says
    "not an error" as a SUCCESS.

  BUG 6 (SIGTERM counted as an agent failure): a command killed by
    Hermes itself (exit -15 SIGTERM, -9 SIGKILL) is an EXTERNAL
    termination, not an agent routing mistake. Counting it as a failure
    inflates the denominator with events the agent never had a choice
    about. Fix: classify these as INTERRUPTED and exclude them from the
    routing denominator (same treatment as an interrupted turn).

  BUG 7 (background-process payload shape): background terminal jobs return
    a DIFFERENT payload shape: the text is in `output_preview` (not
    `output`), and `exit_code` is a STRING ("0"/"1") rather than an int.
    `isinstance(ec, int)` was therefore False for every one of the 88
    such rows, so a background job that really failed was silently
    classified as a success. Fix: read `output_preview` as a text source
    and coerce the exit code to int before comparing.

After the fixes the failure-kind mix changes from
  UNCLASSIFIED 79% / DETERMINISTIC 16% / TRANSIENT 5%
to a distribution that actually reflects the error text.

NOTE ON THE REMAINING UNCLASSIFIED BULK: 1,294 rows have the payload
{"error": null, "exit_code": N, "output": ""} -- a non-zero exit with no
message anywhere. These are genuinely information-free failures (the
command was killed before producing output, or the output was empty by
construction). They are reported as UNCLASSIFIED rather than being
force-fitted into a kind; that is the honest bucket.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys

# ---------------------------------------------------------------- taxonomy

LOCAL_REPAIR = "LOCAL_REPAIR"
RETRY = "RETRY"
REPLAN = "REPLAN"
RETRIEVE_MORE = "RETRIEVE_MORE"
TOOL_FIX = "TOOL_FIX"
ESCALATE = "ESCALATE"

ROUTED = [LOCAL_REPAIR, RETRY, REPLAN, RETRIEVE_MORE, TOOL_FIX, ESCALATE]

# population B buckets (why the turn ended instead of routing)
STOPPED_WITH_MESSAGE = "STOPPED_WITH_MESSAGE"   # agent produced final text
STOPPED_SILENT = "STOPPED_SILENT"               # cron [SILENT] / empty
STOPPED_TRUNCATED = "STOPPED_TRUNCATED"         # turn cut short, no message
STOPPED_UNKNOWN = "STOPPED_UNKNOWN"

STOP_BUCKETS = [STOPPED_WITH_MESSAGE, STOPPED_SILENT, STOPPED_TRUNCATED,
                STOPPED_UNKNOWN]

# --------------------------------------------------------- failure detection

INTERRUPTED = "INTERRUPTED"
TRANSIENT = "TRANSIENT"
DETERMINISTIC = "DETERMINISTIC"
UNCLASSIFIED = "UNCLASSIFIED"

_INTERRUPT_PAT = re.compile(
    r"(?i)(operation interrupted|command interrupted|execution interrupted|"
    r"\[interrupted\]|interrupted —|interrupted by user|"
    r"this turn did not complete|turn did not complete|"
    r"was already running, so its effects are unknown|"
    r"cancelled — .* was skipped|tool execution cancelled)")

_TRANSIENT_PAT = re.compile(
    r"(?i)\b(timed?\s*out|timeout|\b429\b|rate.?limit|too many requests|"
    r"\b50[0234]\b|\b529\b|overload|temporarily unavailable|"
    r"connection reset|connection refused|econnreset|etimedout|"
    r"service unavailable|bad gateway|gateway timeout|"
    r"temporar(?:y|ily) away|provider temporarily unavailable)\b")

_DETERMINISTIC_PAT = re.compile(
    r"(?i)\b(command not found|no such file or directory|enoent|eacces|"
    r"permission denied|not found|unknown option|invalid argument|"
    r"invalid arguments|unexpected keyword|syntaxerror|modulenotfounderror|"
    r"importerror|is not a parameter of|missing required|"
    r"blocked:|not supported|unrecognized|unknown field|"
    r"could not find a match|refusing to|non-zero exit code|"
    r"could not find a version|no matching distribution|"
    r"does not exist|failed to (?:install|resolve|build)|"
    r"unsupported|forbidden|denied)\b")

_READ_TOOLS = {"web_search", "web_extract", "read_file", "search_files",
               "read_file_text", "tool_search", "grep", "glob", "list_files"}
_WRITE_TOOLS = {"write_file", "patch", "edit_file", "create_file", "skill_manage",
                "memory", "todo_list"}

_SILENT_PAT = re.compile(r"(?i)^\s*\[?silent\]?\s*$")

# Hermes annotates benign non-zero exits with an explicit "(not an error)".
_NOT_AN_ERROR_PAT = re.compile(
    r"(?i)(not an error|often normal|expected, not an error|"
    r"files differ \(expected)")

# Signals that HERMES killed the command, not the agent failing.
_SIGNAL_KILL_PAT = re.compile(
    r"(?i)(terminated by signal \d+|sigterm|sigkill|"
    r"kernel oom killer|operation timed out)")

# Exit codes that mean "the process was killed by a signal".
_SIGNAL_EXIT_CODES = {-9, -15, -24, 124, 137, 143}


def classify_failure_kind(text, exit_code=None):
    """INTERRUPTED > DETERMINISTIC > TRANSIENT. Deterministic wins ties:
    a not-found error that also says 'timeout' is still deterministic."""
    if not text:
        if exit_code in _SIGNAL_EXIT_CODES:
            return INTERRUPTED
        return UNCLASSIFIED
    if _INTERRUPT_PAT.search(text):
        return INTERRUPTED
    if _SIGNAL_KILL_PAT.search(text):
        # SIGTERM/SIGKILL/OOM -- external termination, not an agent choice.
        return INTERRUPTED
    if _DETERMINISTIC_PAT.search(text):
        return DETERMINISTIC
    if _TRANSIENT_PAT.search(text):
        return TRANSIENT
    return UNCLASSIFIED


def parse_tool_result(content):
    """Return (is_failure, error_text, exit_code).

    The error_text must be the HUMAN-READABLE failure message, not the JSON
    envelope. v1 returned the whole JSON on the exit_code!=0 branch, which
    silently made 94% of those failures UNCLASSIFIED (BUG 3).

    v3 also:
      * reads `exit_code_meaning` (BUG 4) -- for 1,334 rows the output and
        error fields are both empty and this is the ONLY text available
      * returns is_failure=False when the meaning says "not an error"
        (BUG 5) -- those are successes, not failures
      * surfaces signal kills so they can be classified INTERRUPTED (BUG 6)
    """
    if content is None:
        return False, "", None
    text = content.strip()
    if not text:
        return False, "", None
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
        if isinstance(obj, dict):
            err = obj.get("error")
            status = str(obj.get("status", "")).lower()
            ec = _coerce_exit_code(obj.get("exit_code"))
            meaning = obj.get("exit_code_meaning") or ""
            # BUG 5: explicitly-annotated benign outcomes are NOT failures
            if meaning and _NOT_AN_ERROR_PAT.search(str(meaning)):
                return False, "", ec
            if isinstance(err, str) and err.strip() and err.strip().lower() != "null":
                return True, err.strip(), ec
            if status == "error":
                return True, _error_text(obj) or str(meaning)[:400], ec
            if status in ("interrupted", "killed"):
                return True, _error_text(obj) or str(meaning)[:400], ec
            if ec is not None and ec != 0:
                # BUG 4: exit_code_meaning may be the only text available
                # BUG 7: background jobs carry `output_preview`, not `output`
                return True, (_error_text(obj) or str(meaning).strip()[:400]), ec
            return False, "", ec
    low = text.lower()
    if ("error executing tool" in low or "traceback (most recent call last)" in low
            or "blocked:" in low or "no matches found" in low
            or "refusing to" in low):
        return True, text[:400], None
    return False, "", None


def _coerce_exit_code(v):
    """Exit codes arrive as int for foreground jobs and as a STRING for
    background jobs (BUG 7). Normalise to int, or None when absent."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"-?\d+", s):
            return int(s)
    return None


def _error_text(obj):
    """Pull the human-readable failure message out of a tool result dict.

    Order matters: `output` holds the real stderr for terminal/execute_code,
    `output_preview` holds it for background jobs (BUG 7), `error` holds
    structured errors, `message`/`detail` are fallbacks.
    """
    for key in ("output", "output_preview", "error", "message", "detail", "stderr"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip() and val.strip().lower() != "null":
            return val.strip()[:400]
    # last resort: any key whose value mentions an error token
    for key, val in obj.items():
        if isinstance(val, str) and val.strip():
            low = val.lower()
            if ("error" in low or "failed" in low or "not found" in low
                    or "blocked" in low or "traceback" in low):
                return val.strip()[:400]
    return ""


# --------------------------------------------------- recovery action mapping

def _norm(a):
    return re.sub(r"\s+", " ", a or "").strip().lower()


def classify_recovery(prev_tool, prev_args, next_tool, next_args):
    """Map (failed call, next call) -> recovery action."""
    if next_tool is None:
        return None
    same_tool = (prev_tool == next_tool)
    same_args = _norm(prev_args) == _norm(next_args)
    if same_tool and same_args:
        return RETRY
    if same_tool:
        return TOOL_FIX
    if next_tool in _READ_TOOLS:
        return RETRIEVE_MORE
    if next_tool in _WRITE_TOOLS:
        return LOCAL_REPAIR
    return REPLAN


# --------------------------------------------------------------- traversal

def load_traces(db_path):
    """Load messages, DEDUPLICATED by tool_call_id (BUG 1).

    state.db holds 2,180 tool_call_ids with 2-3 rows each. The earliest id
    for a call id is the authoritative record; later rows are replays.
    """
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = list(con.execute(
        "SELECT id, session_id, role, content, tool_name, tool_call_id, tool_calls "
        "FROM messages ORDER BY session_id, id"))
    con.close()
    return dedupe_tool_rows(rows)


def dedupe_tool_rows(rows):
    """Keep the first row per tool_call_id. Returns rows in original order."""
    seen = set()
    out = []
    for r in rows:
        if r[2] == "tool" and r[5]:
            if r[5] in seen:
                continue
            seen.add(r[5])
        out.append(r)
    return out


def tool_calls_of(row):
    tc = row[6]
    if not tc:
        return []
    try:
        arr = json.loads(tc)
    except Exception:
        return []
    out = []
    for c in (arr if isinstance(arr, list) else []):
        fn = (c.get("function") or {}) if isinstance(c, dict) else {}
        out.append((fn.get("name"), fn.get("arguments") or ""))
    return out


def resolve_tool_names(rows):
    """3-stage linkage: assistant tool_calls[].call_id -> tool_call_id -> name.
    The tool_name column is NULL on many rows; without this the tool
    breakdown loses most of its volume."""
    by_call_id = {}
    for r in rows:
        if r[2] == "assistant" and r[6]:
            try:
                arr = json.loads(r[6])
            except Exception:
                continue
            for c in (arr if isinstance(arr, list) else []):
                if not isinstance(c, dict):
                    continue
                fn = c.get("function") or {}
                cid = c.get("call_id") or c.get("id")
                if cid:
                    by_call_id[cid] = (fn.get("name"), fn.get("arguments") or "")
    resolved = {}
    for r in rows:
        if r[2] == "tool":
            name = r[4]
            if not name and r[5] and r[5] in by_call_id:
                name = by_call_id[r[5]][0]
            resolved[r[0]] = name
    return resolved


def build_call_index(rows):
    """call_id -> (tool_name, arguments). Used for EXACT prev-call linkage.

    v1 approximated this by scanning back for the nearest assistant row and
    taking cands[0]; with 13.3% of assistant rows issuing multiple calls,
    that was wrong for 12.6% of tool rows (BUG 2).
    """
    idx = {}
    for r in rows:
        if r[2] == "assistant" and r[6]:
            try:
                arr = json.loads(r[6])
            except Exception:
                continue
            for c in (arr if isinstance(arr, list) else []):
                if not isinstance(c, dict):
                    continue
                fn = c.get("function") or {}
                cid = c.get("call_id") or c.get("id")
                if cid:
                    idx[cid] = (fn.get("name"), fn.get("arguments") or "")
    return idx


def classify_stop(msgs, i):
    """Why did the turn end here instead of routing? Look at the tail."""
    tail = msgs[i + 1:]
    if not tail:
        return STOPPED_TRUNCATED
    texts = [(mm[3] or "").strip() for mm in tail if mm[2] == "assistant"]
    if not texts:
        return STOPPED_TRUNCATED
    joined = " ".join(t for t in texts if t)
    if not joined:
        return STOPPED_SILENT
    if all(_SILENT_PAT.match(t) for t in texts if t):
        return STOPPED_SILENT
    if _INTERRUPT_PAT.search(joined):
        return STOPPED_TRUNCATED
    return STOPPED_WITH_MESSAGE


def audit(db_path):
    rows = load_traces(db_path)
    name_by_msg = resolve_tool_names(rows)
    call_index = build_call_index(rows)
    sess = collections.OrderedDict()
    for r in rows:
        sess.setdefault(r[1], []).append(r)

    action_counts = collections.Counter()
    kind_counts = collections.Counter()
    kind_x_action = collections.defaultdict(collections.Counter)
    stop_counts = collections.Counter()
    routed_by_tool = collections.defaultdict(collections.Counter)
    tool_x_kind = collections.defaultdict(collections.Counter)
    events = []
    interrupted = 0
    routing_decisions = 0
    terminal_failures = 0
    dedup_removed = 0
    prev_exact = 0
    prev_approx = 0

    for sid, msgs in sess.items():
        n = len(msgs)
        for i, m in enumerate(msgs):
            if m[2] != "tool":
                continue
            is_fail, err_text, ec = parse_tool_result(m[3])
            if not is_fail:
                continue
            kind = classify_failure_kind(err_text, ec)
            kind_counts[kind] += 1
            tname = name_by_msg.get(m[0]) or m[4] or "?"
            tool_x_kind[tname][kind] += 1

            if kind == INTERRUPTED:
                interrupted += 1
                continue

            # ---- EXACT prev-call linkage (BUG 2 fix) ----
            prev_name, prev_args = None, ""
            if m[5] and m[5] in call_index:
                prev_name, prev_args = call_index[m[5]]
                prev_exact += 1
            else:
                for j in range(i - 1, max(-1, i - 8), -1):
                    if msgs[j][2] == "assistant":
                        cands = tool_calls_of(msgs[j])
                        if cands:
                            prev_name, prev_args = cands[0]
                            prev_approx += 1
                            break

            # The NEXT tool call after this failure.
            # NOTE: parallel tool batches mean the next message can be a
            # SIBLING tool result. Breaking there would misclassify
            # "the batch continued" as "the agent gave up".
            next_name, next_args = None, ""
            for j in range(i + 1, min(n, i + 40)):
                if msgs[j][2] == "user":
                    break
                if msgs[j][2] == "assistant":
                    cands = tool_calls_of(msgs[j])
                    if cands:
                        next_name, next_args = cands[0]
                        break

            if next_name is None:
                terminal_failures += 1
                stop = classify_stop(msgs, i)
                stop_counts[stop] += 1
                events.append({
                    "session_id": sid, "message_id": m[0], "tool": tname,
                    "kind": kind, "action": stop, "next_tool": None,
                    "error": err_text[:160],
                })
                continue

            action = classify_recovery(prev_name, prev_args, next_name, next_args)
            routing_decisions += 1
            action_counts[action] += 1
            kind_x_action[kind][action] += 1
            routed_by_tool[tname][action] += 1
            events.append({
                "session_id": sid, "message_id": m[0], "tool": tname,
                "kind": kind, "action": action, "next_tool": next_name,
                "error": err_text[:160],
            })

    return {
        "action_counts": action_counts,
        "kind_counts": kind_counts,
        "kind_x_action": {k: dict(v) for k, v in kind_x_action.items()},
        "stop_counts": stop_counts,
        "routed_by_tool": {k: dict(v) for k, v in routed_by_tool.items()},
        "tool_x_kind": {k: dict(v) for k, v in tool_x_kind.items()},
        "interrupted": interrupted,
        "routing_decisions": routing_decisions,
        "terminal_failures": terminal_failures,
        "prev_exact": prev_exact,
        "prev_approx": prev_approx,
        "events": events,
    }


def summarize(res):
    ac = res["action_counts"]
    rd = res["routing_decisions"]
    total = rd + res["terminal_failures"] + res["interrupted"]
    dist = {k: (ac.get(k, 0) / rd * 100 if rd else 0.0) for k in ROUTED}
    hhi = (sum((ac.get(k, 0) / rd) ** 2 for k in ROUTED) if rd else 0.0)
    top = max(ROUTED, key=lambda k: ac.get(k, 0)) if rd else "?"
    mixes = {}
    for kind, c in res["kind_x_action"].items():
        tot = sum(c.values())
        if not tot:
            continue
        mixes[kind] = {k: round(c.get(k, 0) / tot * 100, 2) for k in ROUTED}
    return {
        "total_failures": total,
        "excluded_interrupted": res["interrupted"],
        "routing_decisions": rd,
        "terminal_failures": res["terminal_failures"],
        "routing_share_pct": round(rd / total * 100, 2) if total else 0.0,
        "terminal_share_pct": round(res["terminal_failures"] / total * 100, 2) if total else 0.0,
        "distribution_pct": {k: round(v, 2) for k, v in dist.items()},
        "dominant_action": top,
        "dominant_pct": round(dist.get(top, 0.0), 2),
        "routing_herfindahl": round(hhi, 4),
        "distinct_actions_used": sum(1 for k in ROUTED if ac.get(k, 0) > 0),
        "failure_kind_counts": dict(res["kind_counts"]),
        "action_mix_by_failure_kind": mixes,
        "stop_reasons": dict(res["stop_counts"]),
        "prev_exact_linkage": res.get("prev_exact", 0),
        "prev_approx_linkage": res.get("prev_approx", 0),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.expanduser("~/.hermes/state.db"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--events", type=int, default=0)
    ap.add_argument("--output", default=None)
    args = ap.parse_args()

    res = audit(args.db)
    summ = summarize(res)

    if args.output:
        sys.path.insert(0, os.path.expanduser("~/.hermes/scripts"))
        from safe_write import safe_write_json
        safe_write_json(args.output, {"summary": summ, "events": res["events"],
                                       "routed_by_tool": res["routed_by_tool"],
                                       "tool_x_kind": res["tool_x_kind"]})

    if args.json:
        print(json.dumps(summ, ensure_ascii=False, indent=2))
    else:
        print("=== recovery-action routing audit ===")
        print(f"tool failures total          : {summ['total_failures']}")
        print(f"excluded (interrupted turn)  : {summ['excluded_interrupted']}")
        print(f"A. routing decisions          : {summ['routing_decisions']}  "
              f"({summ['routing_share_pct']}% of failures)")
        print(f"B. terminal (no further call) : {summ['terminal_failures']}  "
              f"({summ['terminal_share_pct']}%)")
        print(f"prev-call linkage exact/approx: {summ['prev_exact_linkage']}/"
              f"{summ['prev_approx_linkage']}")
        print()
        print("A. recovery action distribution (routing decisions only):")
        for k in ROUTED:
            print(f"  {k:15s} {summ['distribution_pct'].get(k, 0):6.2f}%  ({res['action_counts'].get(k, 0)})")
        print(f"  distinct actions used : {summ['distinct_actions_used']} / 6")
        print(f"  dominant action       : {summ['dominant_action']} ({summ['dominant_pct']}%)")
        print(f"  routing Herfindahl    : {summ['routing_herfindahl']}")
        print()
        print("B. why the turn ended instead of routing:")
        for k in STOP_BUCKETS:
            v = summ["stop_reasons"].get(k, 0)
            pct = v / summ["terminal_failures"] * 100 if summ["terminal_failures"] else 0
            print(f"  {k:22s} {v:5d}  ({pct:.1f}%)")
        print()
        print("failure kinds:")
        for k, v in summ["failure_kind_counts"].items():
            print(f"  {k:15s} {v}")
        print()
        print("action mix by failure kind (does routing depend on the failure?):")
        for kind, mix in summ["action_mix_by_failure_kind"].items():
            top = sorted(((v, k) for k, v in mix.items() if v > 0), reverse=True)[:3]
            print(f"  {kind:15s} " + "  ".join(f"{k}={v}%" for v, k in top))

    if args.events:
        print("\n--- sample events ---")
        for e in res["events"][:args.events]:
            print(f"  [{e['kind']:13s}][{e['action']:22s}] {e['tool']} -> {e['next_tool']} | {e['error'][:60]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
