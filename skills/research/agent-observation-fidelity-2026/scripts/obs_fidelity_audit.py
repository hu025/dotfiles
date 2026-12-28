#!/usr/bin/env python3
"""Observation-fidelity audit: can the agent tell "no result" from "the tool failed"?

The failure mode (arXiv:2612.26750, 2611.28341, 2609.00035): a tool returns
HTTP-200-shaped, well-formed, *empty* or *partial* output. The agent cannot
distinguish that from a legitimate "nothing found", ingests it silently, and
fabricates on top of it.

This script measures the local exposure from Hermes's own trajectory store
(``~/.hermes/state.db`` -> ``messages`` table, role='tool') and from the live
tool surface, then classifies every tool result into exactly one bucket:

    nonempty            - a normal, populated payload
    signalled_*         - the tool told the model something went wrong
                          (status/error/timeout/running)
    loud_failure        - empty output, but an error field or non-zero exit code
    SILENT_EMPTY        - empty output, exit 0, no error  <-- unfaithful
    partial_truncated   - the payload was cut  <-- misleading partial
    zero_count_ambiguous- count==0 with no error/warning field (search-like)
    no_output_field     - a result shape that carries no output at all
    unparsable          - content that is not a JSON object

Exit codes:
    0 - audit ran, no silent-empty exposure found (or --strict not set)
    1 - strict mode and exposure found
    2 - the audit itself could not run (missing db / bad args)

Usage:
    python3 obs_fidelity_audit.py [--db PATH] [--strict] [--json]
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys
from typing import Any

DEFAULT_DB = os.path.expanduser("~/.hermes/state.db")

# ---------------------------------------------------------------------------
# JSON extraction: Hermes appends context text after the JSON object, and
# web_search wraps the payload in an <untrusted_tool_result> tag.  A plain
# json.loads() therefore rejects ~3k rows that are actually fine.
# ---------------------------------------------------------------------------

_DEC = json.JSONDecoder()
_UNTRUSTED_OPEN = "<untrusted_tool_result"


def leading_json(text: str) -> dict[str, Any] | None:
    """Return the first JSON object embedded in *text*, or None.

    Tolerates three real shapes seen in state.db:
      1. a plain JSON object;
      2. Hermes appending context text AFTER the object
         (``{"total_count": 0}  [Subdirectory context discovered: ...]``);
      3. an ``<untrusted_tool_result source="...">`` wrapper whose payload is
         a JSON object nested after a block of prose (web_search/web_extract).

    Shape 3 needs the first ``{`` to be located AFTER the wrapper's prose, so
    the scan is anchored on the wrapper, not on the start of the string.
    """
    if not text:
        return None
    s = text.strip()
    if s.startswith(_UNTRUSTED_OPEN):
        close = s.find(">", s.find("source="))
        if close == -1:
            return None
        body = s[close + 1:]
        # The wrapper's prose mentions JSON in prose; find the first '{' that
        # actually starts an object.
        start = body.find("{")
        if start == -1:
            return None
        s = body[start:].lstrip()
    else:
        # Hermes may put a leading banner before the object; anchor on the
        # first '{' so trailing/leading context does not defeat the parse.
        start = s.find("{")
        if start == -1:
            return None
        s = s[start:]
    try:
        obj, _end = _DEC.raw_decode(s)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

SIGNALLED_STATUSES = ("running", "timeout", "error", "partial", "cancelled", "failed")


def classify(d: dict[str, Any]) -> tuple[str, str | None]:
    """Classify one tool result dict -> (class, detail).

    Order matters: an explicit status wins, then truncation, then the
    output/error fields.
    """
    status = d.get("status")
    if isinstance(status, str) and status.lower() in SIGNALLED_STATUSES:
        return "signalled_" + status.lower(), status

    # A cut payload is a *misleading partial*: the model sees plausible but
    # incomplete data and cannot tell from the payload alone.
    if d.get("stdout_truncated") or d.get("truncated") or d.get("truncated_lines"):
        return "partial_truncated", None

    if "output" not in d:
        # A search-like result: count 0 with no error/warning field is
        # ambiguous ("nothing matched" vs "the search failed").
        if d.get("total_count") == 0 and not d.get("error") and not d.get("warning"):
            return "zero_count_ambiguous", None
        return "no_output_field", None

    out = d.get("output")
    if out is None:
        return "no_output_field", None
    if not isinstance(out, str):
        return "nonstr_output", None

    if out.strip() == "":
        err = d.get("error")
        exit_code = d.get("exit_code")
        if err or (exit_code not in (0, None)):
            # Loud: the model was told.
            return "loud_failure", f"exit={exit_code} err={str(err)[:80]}"
        # Silent: exit 0, no error, nothing in the output.  The model has no
        # way to tell "nothing found" from "the tool never really ran".
        return "SILENT_EMPTY", None

    return "nonempty", None


# ---------------------------------------------------------------------------
# Trajectory audit
# ---------------------------------------------------------------------------


def load_tool_rows(db_path: str) -> list[tuple[int, str, str | None, str | None, str]]:
    """Return [(row_id, session_id, tool_name, tool_call_id, content)] for tool rows.

    Only tool rows are returned, but the *whole* message table is also needed
    to resolve the tool name and to look at what the agent did next; those
    helpers re-query the db themselves.
    """
    if not os.path.exists(db_path):
        print(f"ERROR: state db not found: {db_path}", file=sys.stderr)
        raise SystemExit(2)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, session_id, role, content, tool_calls, tool_call_id, tool_name "
        "FROM messages ORDER BY id"
    )
    rows = cur.fetchall()
    conn.close()

    # Map tool_call_id -> tool name from the assistant rows that issued them.
    call_to_name: dict[str, str] = {}
    for r in rows:
        if r[2] != "assistant" or not r[4]:
            continue
        try:
            tcs = json.loads(r[4])
        except Exception:
            continue
        if not isinstance(tcs, list):
            continue
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            cid = tc.get("call_id")
            if cid and fn.get("name"):
                call_to_name[cid] = fn["name"]

    out = []
    for r in rows:
        if r[2] != "tool" or not r[3]:
            continue
        name = r[6] or call_to_name.get(r[5] or "") or None
        out.append((r[0], r[1], name, r[5], r[3]))
    return out


def load_session_index(db_path: str) -> dict[str, list]:
    """session_id -> ordered list of EVERY message row in that session.

    The behaviour audit needs assistant rows too, and they are interleaved
    with tool rows (an assistant row that made a call comes *before* its
    tool row, but the next assistant row comes *after* it).
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, session_id, role, content, tool_calls, tool_call_id, tool_name "
        "FROM messages ORDER BY id"
    )
    rows = cur.fetchall()
    conn.close()
    by_session: dict[str, list] = collections.defaultdict(list)
    for r in rows:
        by_session[r[1]].append(r)
    return by_session


def classify_all(rows) -> tuple[collections.Counter, list[tuple], dict]:
    """Classify every tool row.

    Returns (counts, buckets, details) where each bucket entry is the
    5-tuple (row_id, session_id, tool_name, tool_call_id, content) so the
    entry can be fed straight into behaviour_after()/terminal_commands_for().
    """
    counts: collections.Counter = collections.Counter()
    buckets: dict[str, list[tuple]] = collections.defaultdict(list)
    for row in rows:
        row_id, session_id, tool_name, call_id, content = row
        d = leading_json(content)
        if d is None:
            counts["unparsable"] += 1
            buckets["unparsable"].append(row)
            continue
        cls, _detail = classify(d)
        counts[cls] += 1
        buckets[cls].append(row)
    return counts, buckets, {}


def behaviour_after(by_session: dict[str, list], target_ids) -> collections.Counter:
    """What does the agent do right after a tool result of the given ids?

    This is the local analogue of the papers' "silent ingestion" measurement:
    a silent failure that leads straight to a text answer is a fabrication
    risk; one that leads to another tool call is a retry (still costly, but
    recoverable).

    *by_session* must contain EVERY message row of a session (assistant rows
    included) -- see load_session_index().  The tool rows alone cannot answer
    "what did the agent do next".
    """
    beh: collections.Counter = collections.Counter()
    for row_id, session_id, _name, _call_id, _content in target_ids:
        lst = by_session.get(session_id, [])
        idx = next((j for j, rr in enumerate(lst) if rr[0] == row_id), None)
        if idx is None:
            beh["row_not_in_session"] += 1
            continue
        nxt = None
        for k in range(idx + 1, len(lst)):
            if lst[k][2] == "assistant" and (lst[k][3] or lst[k][4]):
                nxt = lst[k]
                break
        if nxt is None:
            beh["no_followup"] += 1
            continue
        if nxt[4]:
            beh["retried_or_called_more_tools"] += 1
        elif nxt[3] and len(nxt[3].strip()) > 80:
            beh["answered_in_text"] += 1
        elif nxt[3]:
            beh["short_reply"] += 1
        else:
            beh["empty_reply"] += 1
    return beh


# ---------------------------------------------------------------------------
# Command-shape root cause: WHY does the terminal return an empty payload?
# ---------------------------------------------------------------------------

_REDIRECT = re.compile(r"(?<![0-9<>])>\s*[^\s|&;]+")
_PIPE_CONSUMER = re.compile(r"\|\s*(?:head|tail|cat|tee|wc|sort|uniq)\b")
_OR_TRUE = re.compile(r"\|\|\s*(?:echo\b|printf\b|true\b|:)")
_STDERR_DISCARD = re.compile(r"2>\s*/dev/null")


def command_shape(command: str) -> str:
    """Classify the shell shape that makes stdout empty while exit stays 0."""
    cmd = command or ""
    if _REDIRECT.search(cmd):
        return "redirects stdout to a file"
    if _PIPE_CONSUMER.search(cmd):
        return "piped into a pass-through consumer"
    if _OR_TRUE.search(cmd):
        return "`|| true` swallows the status"
    if _STDERR_DISCARD.search(cmd):
        return "stderr discarded"
    return "other"


def terminal_commands_for(by_session: dict[str, list], ids) -> list[str]:
    """Recover the shell command that produced each of the given tool rows."""
    cmds: list[str] = []
    for row_id, session_id, _name, _call_id, _content in ids:
        lst = by_session.get(session_id, [])
        idx = next((j for j, rr in enumerate(lst) if rr[0] == row_id), None)
        if idx is None:
            continue
        call_id = lst[idx][5] if len(lst[idx]) > 5 else None
        for j in range(idx - 1, -1, -1):
            if lst[j][2] != "assistant" or not lst[j][4]:
                continue
            try:
                tcs = json.loads(lst[j][4])
            except Exception:
                continue
            if not isinstance(tcs, list):
                continue
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                if fn.get("name") != "terminal":
                    continue
                if call_id and tc.get("call_id") != call_id:
                    continue
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    continue
                if isinstance(args, dict) and args.get("command"):
                    cmds.append(args["command"])
                break
            else:
                continue
            break
    return cmds


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description="Observation-fidelity audit of Hermes tool results")
    ap.add_argument("--db", default=DEFAULT_DB, help="path to state.db")
    ap.add_argument("--strict", action="store_true", help="exit 1 when silent-empty exposure is found")
    ap.add_argument("--json", action="store_true", dest="as_json", help="machine-readable output")
    args = ap.parse_args()

    rows = load_tool_rows(args.db)
    by_session = load_session_index(args.db)
    counts, buckets, _ = classify_all(rows)
    silent = buckets.get("SILENT_EMPTY", [])
    loud = buckets.get("loud_failure", [])
    ambiguous = buckets.get("zero_count_ambiguous", [])

    b_silent = behaviour_after(by_session, silent)
    b_loud = behaviour_after(by_session, loud)

    shapes = collections.Counter(command_shape(c) for c in terminal_commands_for(by_session, silent))
    silent_by_tool = collections.Counter(r[2] or "?" for r in silent)

    total = sum(counts.values())
    payload_classes = counts["SILENT_EMPTY"] + counts["loud_failure"] + counts["partial_truncated"]

    report: dict[str, Any] = {
        "db": args.db,
        "tool_rows": total,
        "classes": dict(counts),
        "silent_empty": {
            "count": len(silent),
            "by_tool": dict(silent_by_tool.most_common()),
            "behaviour_after": dict(b_silent),
        },
        "loud_failure": {
            "count": len(loud),
            "behaviour_after": dict(b_loud),
        },
        "zero_count_ambiguous": len(ambiguous),
        "partial_truncated": counts["partial_truncated"],
        "silent_empty_root_cause_shapes": dict(shapes.most_common()),
        "rates": {
            "silent_share_of_empty_payloads": (
                round(len(silent) / (len(silent) + len(loud)), 4)
                if (len(silent) + len(loud))
                else 0.0
            ),
            "silent_share_of_all_tool_results": round(len(silent) / total, 4) if total else 0.0,
            "silent_share_of_payload_classes": (
                round(len(silent) / payload_classes, 4) if payload_classes else 0.0
            ),
        },
    }

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 72)
        print("OBSERVATION-FIDELITY AUDIT - Hermes tool results")
        print("=" * 72)
        print(f"db: {args.db}")
        print(f"tool result rows: {total}")
        print()
        print("--- classification ---")
        for k, v in counts.most_common():
            print(f"  {v:6d}  {k}")
        print()
        print("--- the unfaithful class ---")
        print(f"  SILENT_EMPTY (empty payload, exit 0, no error): {len(silent)}")
        for t, n in silent_by_tool.most_common(6):
            print(f"      {n:5d}  {t}")
        print(f"  zero_count_ambiguous (count==0, no error field): {len(ambiguous)}")
        print(f"  partial_truncated (misleading partial):          {counts['partial_truncated']}")
        print()
        print("--- agent behaviour right after the result ---")
        print(f"  {'behaviour':32s} {'SILENT_EMPTY':>14s} {'LOUD_FAILURE':>14s}")
        for k in sorted(set(b_silent) | set(b_loud)):
            print(f"  {k:32s} {b_silent[k]:8d} {b_loud[k]:8d}")
        print()
        print("--- root cause: which shell shape empties stdout while exit stays 0 ---")
        for s, n in shapes.most_common():
            print(f"  {n:5d}  {s}")
        print()
        print("--- rates ---")
        for k, v in report["rates"].items():
            print(f"  {k:42s} {v}")

    if args.strict and silent:
        print("\nSTRICT: silent-empty exposure present.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
