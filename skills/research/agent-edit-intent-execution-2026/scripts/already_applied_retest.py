#!/usr/bin/env python3
"""Corrected re-test of is_already_applied.

The first draft passed the literal two-character sequence backslash+n where a
newline was intended ('line two\\n' in the source), so the new_string never matched
the content and the function correctly returned False.  That was a TEST bug, not a
code bug.  Re-run with explicit, unambiguous values.

Direction matters: a FALSE NEGATIVE (returns False when the edit really is already
present) makes the agent re-apply and get an error -- fail-closed, safe.
A FALSE POSITIVE (returns True when it is not already present) fabricates a success
-- fail-open, dangerous.  Both directions are probed.
"""
import json
import os
import sys

HERMES = os.path.expanduser("~/.hermes/hermes-agent")
sys.path.insert(0, HERMES)
from tools.builtin.files.fuzzy import is_already_applied  # noqa: E402

NL = "\n"
content = "line one" + NL + "line two" + NL

cases = [
    # (label, content, old, new, expected, direction)
    ("identical_old_new", content, "line one", "line one", True, "neutral"),
    ("new_present_old_absent", "line two" + NL, "line one", "line two" + NL, True, "false-negative risk"),
    ("new_too_short_4", "abcd", "line one", "abcd", False, "correct"),
    ("both_present", content, "line one", "line two", False, "correct"),
    ("new_absent", content, "line one", "line three" + NL, False, "correct"),
    ("empty_new", content, "line one", "", False, "correct"),
    ("old_still_present_and_new_present", content, "line one", "line one", True, "neutral"),
    ("old_absent_new_absent", "zzz" + NL, "line one", "line two" + NL, False, "correct"),
]

rows = []
ok = True
for label, c, o, n, exp, direction in cases:
    got = is_already_applied(c, o, n)
    agree = (got == exp)
    ok = ok and agree
    rows.append({"label": label, "expected": exp, "got": got, "agree": agree,
                 "direction": direction,
                 "old": o, "new": n, "content": c})
    print(f"{'OK ' if agree else 'MISMATCH'} {label:36} expected={exp!s:5} got={got!s:5}  ({direction})")

print(f"\n{sum(1 for r in rows if r['agree'])}/{len(rows)} cases as specified")
out = os.path.join(os.path.expanduser("~/.hermes/cache/scratch"), "already_applied_results.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump({"rows": rows, "all_agree": ok}, f, ensure_ascii=False, indent=2)
print("written:", out)
sys.exit(0 if ok else 1)
