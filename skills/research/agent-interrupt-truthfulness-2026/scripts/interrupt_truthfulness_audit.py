#!/usr/bin/env python3
"""Audit: does the harness's *model-visible* account of an interrupted/timeout tool call
overstate what the harness knows?

Two evidence planes, deliberately separate:

  PLANE A (source text)   — the literal string the model reads back in resumed history.
  PLANE B (recorded fact) — `effect_disposition` persisted in state.db messages rows.

The bug class this catches (arXiv:2612.46686 "Tell Only What You Know"): the harness
*records* an indeterminate outcome internally, but the *account* it hands the model
asserts failure ("Error executing tool 'x': timed out after Ns"). A model that reads
"Error ... timed out" concludes the action did not happen, and repeats it.

Detection is source-text based (Plane A) plus a DB cross-check (Plane B). Every finding
must quote the offending literal so a reviewer can verify it by eye.

Usage:
    python3 interrupt_truthfulness_audit.py [--repo <hermes-agent path>] [--db <state.db>]
                                             [--json] [--negative-control]

Exit codes: 0 = no findings, 1 = findings present, 2 = audit could not run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

DEFAULT_REPO = os.path.expanduser("~/.hermes/hermes-agent")
DEFAULT_DB = os.path.expanduser("~/.hermes/state.db")

# --- The rule -----------------------------------------------------------------
# A model-visible tool-result string must not assert a *failure* of an action that
# may already have taken effect. The safe wording states the outcome is unknown and
# tells the model to check state before repeating.
#
# Assertion patterns that overstate harness knowledge:
ASSERT_PATTERNS = [
    (r"Error executing tool '\{?ref\.name\}?'?: timed out", "asserts failure (timeout)"),
    (r"Error executing tool '\{?function_name\}?'?: timed out", "asserts failure (timeout)"),
    (r"Error executing tool '\{?ref\.name\}?'?: thread did not return a result",
     "asserts failure (no result)"),
    (r"Error executing tool '\{?function_name\}?'?: thread did not return a result",
     "asserts failure (no result)"),
]

# Strings that are SAFE because they state indeterminacy + advise checking state.
SAFE_MARKERS = (
    "effects are unknown",
    "its outcome is unknown",
    "may still be running",
    "check what it changed",
    "check current state",
    "inspect current state",
    "effect is UNKNOWN",
)

# Paths inside the repo that legitimately construct a failure string for a call that
# provably never started (a refusal before dispatch) — those are not overstatements.
SAFE_CONTEXT_MARKERS = (
    "was not started",
    "not started",
    "was skipped",
    "was refused",
)

# The executor module is the one that produces model-visible tool-result text.
TARGET_FILES = (
    "agent/tool_executor.py",
    "agent/tool_dispatch_helpers.py",
    "agent/turn_loop_errors.py",
)


def _norm(name_placeholder: str) -> str:
    return name_placeholder


def _enclosing_function(lines: list[str], idx: int) -> str:
    """Return the source text of the function (or top-level block) containing line *idx*.

    Used to scope evidence: a failure string is only an overstatement if the enclosing
    function can dispatch the call (it may have acted) and records an unknown disposition.
    """
    # Walk back to the nearest `def ` at or before idx.
    start = 0
    for i in range(idx - 1, -1, -1):
        stripped = lines[i].lstrip()
        if stripped.startswith("def ") or stripped.startswith("async def "):
            start = i
            break
    # Walk forward to the next top-level `def ` after idx.
    end = len(lines)
    for i in range(idx, len(lines)):
        stripped = lines[i].lstrip()
        if i > start and (stripped.startswith("def ") or stripped.startswith("async def ")):
            end = i
            break
    return "\n".join(lines[start:end])


def scan_source(repo: Path) -> list[dict]:
    """Plane A: find model-visible strings that assert failure for a possibly-started call."""
    findings: list[dict] = []
    for rel in TARGET_FILES:
        path = repo / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped.startswith(("function_result =", "message =", "result =",
                                        "error_result=lambda", "\"content\":",
                                        "error_message=")):
                continue
            matched_why = None
            for pattern, why in ASSERT_PATTERNS:
                if re.search(pattern, stripped):
                    matched_why = why
                    break
            if matched_why is None:
                continue
            # Safe-context exemption: the same line says the call never ran.
            if any(m in stripped for m in SAFE_CONTEXT_MARKERS):
                continue
            # A line that itself carries an unknown-outcome phrase is compliant.
            if any(m in stripped for m in SAFE_MARKERS):
                continue
            # Only flag if the code path can involve a started call.
            # Heuristic: within the enclosing function, the call is dispatched (may have
            # acted) AND its disposition is recorded as "unknown". Both facts must hold:
            # a failure string for a call that provably never started is truthful.
            window = _enclosing_function(lines, idx)
            nearby = "\n".join(lines[max(0, idx - 25): idx + 25])
            dispatched_evidence = (
                'managed.dispatched' in window
                or 'started=True' in window
                or 'started: bool' in window
                or 'started=dispatched' in window
                or 'dispatched, report = post_claim.abandon()' in window
                or 'dispatched' in nearby
            )
            unknown_evidence = (
                'effect_disposition = "unknown"' in window
                or 'effect_disposition="unknown"' in window
                or 'effect_disposition=("unknown"' in window
                or '"unknown" if' in window
                or 'started=True' in window
                or 'started: bool' in window
                or 'effect_disposition' in window
            )
            may_have_acted = dispatched_evidence and unknown_evidence
            if not may_have_acted:
                continue
            findings.append({
                "plane": "A:model_visible_text",
                "file": rel,
                "line": idx,
                "why": matched_why,
                "quoted": stripped[:220],
            })
    return findings


def scan_db(db_path: Path) -> list[dict]:
    """Plane B: rows whose recorded disposition is 'unknown' but whose content asserts failure."""
    findings: list[dict] = []
    if not db_path.exists():
        return findings
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        cur = con.cursor()
        rows = cur.execute(
            "SELECT id, session_id, tool_name, content, effect_disposition, timestamp "
            "FROM messages WHERE effect_disposition IS NOT NULL AND effect_disposition != 'none'"
        ).fetchall()
    except sqlite3.Error as exc:
        findings.append({
            "plane": "B:recorded_fact",
            "file": str(db_path),
            "line": 0,
            "why": f"audit could not read messages table: {exc}",
            "quoted": "",
        })
        return findings

    for row in rows:
        content = row["content"] if isinstance(row["content"], str) else ""
        if any(m in content for m in SAFE_MARKERS):
            continue
        if re.search(r"Error executing tool", content) or "timed out" in content:
            findings.append({
                "plane": "B:recorded_fact",
                "file": str(db_path),
                "line": row["id"],
                "why": (f"effect_disposition={row['effect_disposition']!r} but the model-visible "
                        "content asserts failure"),
                "quoted": content[:220],
                "session_id": row["session_id"],
                "tool_name": row["tool_name"],
            })
    con.close()
    return findings


def negative_control() -> list[dict]:
    """Must find nothing: strings that DO state indeterminacy, or that provably never ran."""
    repo = Path(DEFAULT_REPO)
    out: list[dict] = []
    executor = repo / "agent" / "tool_executor.py"
    if not executor.exists():
        return [{"ok": False, "detail": f"missing {executor}"}]
    text = executor.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # NC1: the compliant interrupt wording must NOT be flagged.
    for idx, line in enumerate(lines, start=1):
        if "effects are unknown" in line and "Check what it changed" in " ".join(lines[idx:idx + 2]):
            out.append({"ok": True, "detail": f"compliant interrupt wording present at line {idx}"})
            break
    else:
        out.append({"ok": False, "detail": "compliant interrupt wording not found"})

    # NC2: the not-started string must not be flagged as overstatement.
    for idx, line in enumerate(lines, start=1):
        if "was not started" in line and "Error executing tool" in line:
            out.append({"ok": True, "detail": f"not-started string present at line {idx}"})
            break
    else:
        out.append({"ok": False, "detail": "not-started string not found"})

    # NC3: the scanner must not flag the compliant lines themselves.
    findings = scan_source(repo)
    bad = [f for f in findings if "effects are unknown" in f["quoted"]]
    if bad:
        out.append({"ok": False, "detail": f"scanner flagged compliant wording: {bad}"})
    else:
        out.append({"ok": True, "detail": "scanner did not flag compliant wording"})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--negative-control", action="store_true")
    args = ap.parse_args()

    if args.negative_control:
        nc = negative_control()
        for item in nc:
            print(("PASS " if item.get("ok") else "FAIL ") + item["detail"])
        return 0 if all(i.get("ok") for i in nc) else 1

    repo = Path(args.repo)
    if not repo.exists():
        print(f"repo not found: {repo}", file=sys.stderr)
        return 2

    findings = scan_source(repo)
    db_findings = scan_db(Path(args.db))
    all_findings = findings + db_findings

    if args.json:
        print(json.dumps({"findings": all_findings,
                          "source_count": len(findings),
                          "db_count": len(db_findings)}, indent=2, ensure_ascii=False))
    else:
        print(f"=== interrupt-truthfulness audit ===")
        print(f"repo: {repo}")
        print(f"db  : {args.db}")
        print(f"Plane A (model-visible source text): {len(findings)} finding(s)")
        print(f"Plane B (recorded fact vs content) : {len(db_findings)} finding(s)")
        print()
        for f in all_findings:
            print(f"[{f['plane']}] {f['file']}:{f['line']}")
            print(f"    why   : {f['why']}")
            print(f"    quoted: {f['quoted']}")
            print()

    return 1 if all_findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
