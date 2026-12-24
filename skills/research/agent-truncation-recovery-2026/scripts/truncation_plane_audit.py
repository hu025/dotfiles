#!/usr/bin/env python3
"""Audit the *output-truncation recovery* plane of a Hermes Agent installation.

What it audits
--------------
The layer between "the model's reply was cut off" and "the agent decides what to do
about it".  In Hermes that layer is:

  agent/turn_truncation.py        streaming path  -> bounded retries + max_tokens boost
  agent/turn_tool_validation.py    non-streaming  -> invalid-JSON / truncated-args branch
  agent/chat_completion_helpers.py detection of "args cut mid-stream" + the
                                   clean-EOF-vs-output-cap discrimination
  agent/turn_failure_copy.py      the user-facing copy for each failure class

Five checks, each ENFORCED/GAP, each backed by the source text it found:

  A  symmetric recovery      streaming path retries a truncated tool call; the
                             non-streaming path hard-stops the turn on the same defect
  B  actionable guidance     a truncated-tool-call retry tells the model how to
                             produce smaller arguments instead of re-running blind
  C  no-op retry guard       the max_tokens boost is compared against the cap that
                             was actually sent, so a retry that cannot help stops
  D  observable give-up      the give-up path reaches the normal turn-finalizer, so
                             the turn end is visible in the transcript
  E  payload completeness    a tool payload whose JSON is valid but whose embedded
                             code/structure is incomplete is caught before execution

Usage
-----
  python3 truncation_plane_audit.py                 # human-readable report
  python3 truncation_plane_audit.py --json          # machine-readable
  python3 truncation_plane_audit.py --self-test     # assertions incl. reverse controls
  python3 truncation_plane_audit.py --repo /path/to/hermes-agent

Exit code: 0 = audit ran (GAPs are a finding, not an error), 2 = audit could not run.

Reverse controls (why this script is not a rubber stamp)
----------------------------------------------------------
Every check is written as a *predicate over source text*, and --self-test feeds the
auditor synthetic source trees that must flip each verdict:

  * a REPAIRED tree (all five defects fixed)  -> every check must report ENFORCED
  * an EMPTY tree                             -> every check must report GAP
  * a tree with the checks' keywords renamed  -> every check must report GAP
  * a fixture carrying only the C fix          -> only C flips to ENFORCED

The "repaired" fixtures are synthetic text, not shipped Hermes code: they prove the
auditor *can* report ENFORCED, which is what makes its GAP verdicts meaningful.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any

DEFAULT_REPO = os.path.expanduser("~/.hermes/hermes-agent")

FILES = {
    "truncation": "agent/turn_truncation.py",
    "validation": "agent/turn_tool_validation.py",
    "helpers": "agent/chat_completion_helpers.py",
    "failure_copy": "agent/turn_failure_copy.py",
}


# --------------------------------------------------------------------------
# source loading + small text helpers
# --------------------------------------------------------------------------
def load_sources(repo: str) -> tuple[dict[str, str], list[str]]:
    """Return (source_text_by_role, missing_roles)."""
    src: dict[str, str] = {}
    missing: list[str] = []
    for role, rel in FILES.items():
        path = os.path.join(repo, rel)
        try:
            src[role] = open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            src[role] = ""
            missing.append(role)
    return src, missing


def region(text: str, marker: str, window: int = 2500) -> str:
    """Text following *marker* (up to *window* chars).  '' when the marker is absent."""
    i = text.find(marker)
    if i < 0:
        return ""
    return text[i:i + window]


def func_body(text: str, name: str, window: int = 2500) -> str:
    """Body of ``def name(`` up to *window* chars."""
    m = re.search(rf"def\s+{re.escape(name)}\s*\(", text)
    if not m:
        return ""
    return text[m.end():m.end() + window]


# --------------------------------------------------------------------------
# the five checks
# --------------------------------------------------------------------------
def check_a_symmetric_recovery(src: dict[str, str]) -> tuple[bool, str]:
    """Both entry points must recover from the same defect, not one of them."""
    tt = src.get("truncation", "")
    tv = src.get("validation", "")

    # Streaming path: a truncated tool call is retried (the turn continues).
    streaming_retries = bool(
        re.search(r"truncated_tool_call_retries\s*<\s*\d+", tt)
        and re.search(r"truncated_tool_call_retries\s*\+=\s*1", tt)
        and re.search(r'st\.done\("continue"\)|"continue"', tt)
    )

    # Non-streaming path: locate the branch that detects args cut off mid-JSON.
    # The marker may be spelled `_truncated = any(` or `truncated = any(`.
    m = re.search(r"_?truncated\s*=\s*any\(", tv)
    branch = tv[m.end():m.end() + 3000] if m else ""
    detected = bool(m)
    branch_retries = bool(re.search(r'return\s*"continue"', branch)) or bool(
        re.search(r"recover_from_truncation", branch))
    branch_hardstops = bool(re.search(r'return\s*"return"\s*,\s*_partial_exit\(', branch))
    shared = bool(re.search(r"recover_from_truncation\(", branch)) or bool(
        re.search(r"from\s+agent\.turn_truncation\s+import", tv))

    # ENFORCED: the truncated-args defect converges on ONE recovery policy.
    ok = detected and streaming_retries and (shared or branch_retries) and not (
        branch_hardstops and not shared)
    ev = (
        f"truncated-args detected on the non-streaming path={detected}; "
        f"that branch retries instead of ending the turn={branch_retries}; "
        f"that branch hard-stops the turn={branch_hardstops}; "
        f"both paths converge on one shared recovery helper={shared}; "
        f"streaming path retries a truncated tool call={streaming_retries} "
        f"-> same defect, two entry points, opposite outcomes"
    )
    return ok, ev


def check_b_actionable_guidance(src: dict[str, str]) -> tuple[bool, str]:
    """The retry must change the model's next attempt, not repeat it blind."""
    tt = src.get("truncation", "")
    tv = src.get("validation", "")
    blob = tt + "\n" + tv

    strategy = bool(re.search(
        r"concise|shorter\s+arg|smaller\s+(arg|chunk|write|call)|split\s+.{0,40}(write|call|arg)",
        blob, re.I))
    injected = bool(re.search(
        r"append_message\([^)\n]{0,200}(hint|nudge|concise)"
        r"|(?:hint|nudge)[^\n]{0,140}append_message"
        r"|_length_continuation_nudge",
        blob, re.I))
    blind_rerun = bool(re.search(r'st\.done\("continue"\)', tt))

    ok = strategy and injected
    ev = (
        f"smaller-argument strategy text present={strategy}; "
        f"guidance injected into the conversation={injected}; "
        f"blind re-run of the identical request present={blind_rerun} "
        f"-> a retry that repeats the same request gives the model no new "
        f"information, so it truncates again for the same reason"
    )
    return ok, ev


def check_c_noop_retry_guard(src: dict[str, str]) -> tuple[bool, str]:
    """A retry whose budget did not grow cannot succeed; it must not repeat."""
    tt = src.get("truncation", "")
    guard = bool(re.search(
        r"(previous|prev|last|sent|prior|old)\w*[_ ]?(cap|output|max|budget|boost)", tt, re.I)
        and re.search(r"(<=|<|>=|>|==)\s*\w*(cap|output|budget|boost)", tt, re.I))
    breaks = bool(re.search(r"\bbreak\b", tt)) and bool(
        re.search(r"boost\w*\s*(<=|<|==)\s*\w*", tt))
    ok = guard or breaks
    ev = (
        f"comparison against the previously-sent cap={guard}; "
        f"retry-loop break-out when the cap did not grow={breaks} "
        f"-> boosted_output_cap() can return the same cap for retries 2..N, "
        f"making those retries deterministic no-ops that only burn budget"
    )
    return ok, ev


def check_d_observable_giveup(src: dict[str, str]) -> tuple[bool, str]:
    """The give-up path must reach the turn finalizer so the end is visible."""
    tv = src.get("validation", "")
    tt = src.get("truncation", "")

    body = func_body(tv, "_partial_exit", 2000)
    # A *call* to the finalizer, not a mention of it in prose (the current source
    # says "This path never reaches finalize_turn" in its docstring -- that must
    # not be mistaken for the finalizer actually being reached).
    reaches_finalizer = bool(re.search(r"finalize_turn\s*\(|_finalize_turn\s*\(", body))
    persists_only = bool(re.search(r"_persist_session\(", body)) and not reaches_finalizer
    documented_bypass = bool(re.search(r"never reaches finalize_turn", tv + tt))
    marker = bool(re.search(r"Turn ended|turn_end_marker|_stamp_turn_end", tt + tv, re.I))

    ok = reaches_finalizer and marker
    ev = (
        f"_partial_exit reaches the turn finalizer={reaches_finalizer}; "
        f"it persists and returns without finalizing={persists_only}; "
        f"the bypass is documented in the source={documented_bypass}; "
        f"a turn-end marker is emitted={marker} "
        f"-> a crashed turn is indistinguishable from an idle one in the log"
    )
    return ok, ev


def check_e_payload_completeness(src: dict[str, str]) -> tuple[bool, str]:
    """A payload that is valid JSON but structurally incomplete must be caught."""
    blob = "\n".join(src.values())
    helper = bool(re.search(r"_python_source_errors|source_errors|payload_completeness", blob))
    pre_exec = bool(re.search(r"compile\(|ast\.parse\(", blob)) and bool(
        re.search(r"SyntaxError", blob))
    ok = helper and pre_exec
    ev = (
        f"completeness helper present={helper}; "
        f"pre-execution structural check present={pre_exec} "
        f"-> valid JSON carrying incomplete code reaches the interpreter and "
        f"explodes there instead of being refused with an actionable message"
    )
    return ok, ev


CHECKS = [
    ("A", "symmetric recovery across entry points", check_a_symmetric_recovery),
    ("B", "actionable guidance on the truncated-tool-call retry", check_b_actionable_guidance),
    ("C", "no-op retry guard on the max_tokens boost", check_c_noop_retry_guard),
    ("D", "observable give-up path", check_d_observable_giveup),
    ("E", "pre-execution payload completeness check", check_e_payload_completeness),
]


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------
def audit(repo: str) -> dict[str, Any]:
    src, missing = load_sources(repo)
    if missing:
        return {
            "repo": repo,
            "error": f"missing source files: {', '.join(missing)}",
            "checks": [],
            "summary": {"enforced": 0, "gap": 0, "error": len(missing)},
        }
    results = []
    for gid, desc, fn in CHECKS:
        ok, ev = fn(src)
        results.append({
            "id": gid,
            "description": desc,
            "verdict": "ENFORCED" if ok else "GAP",
            "evidence": ev,
        })
    return {
        "repo": repo,
        "checks": results,
        "summary": {
            "enforced": sum(1 for r in results if r["verdict"] == "ENFORCED"),
            "gap": sum(1 for r in results if r["verdict"] == "GAP"),
            "error": 0,
        },
    }


def _wrap(text: str, width: int) -> list[str]:
    words, line, lines = text.split(), "", []
    for w in words:
        if len(line) + len(w) + 1 > width:
            lines.append(line)
            line = w
        else:
            line = (line + " " + w).strip()
    if line:
        lines.append(line)
    return lines


def render(res: dict[str, Any]) -> str:
    out = []
    out.append("=" * 78)
    out.append("OUTPUT-TRUNCATION RECOVERY PLANE AUDIT")
    out.append(f"repo: {res['repo']}")
    out.append("=" * 78)
    if res.get("error"):
        out.append(f"ERROR: {res['error']}")
        return "\n".join(out)
    for c in res["checks"]:
        out.append("")
        out.append(f"[{c['id']}] {c['verdict']:<9} {c['description']}")
        for chunk in _wrap(c["evidence"], 72):
            out.append(f"      {chunk}")
    s = res["summary"]
    out.append("")
    out.append("=" * 78)
    out.append(f"{s['enforced']} ENFORCED / {s['gap']} GAP")
    return "\n".join(out)


# --------------------------------------------------------------------------
# self-test (with reverse controls)
# --------------------------------------------------------------------------
def _repaired_fixtures() -> dict[str, str]:
    """Synthetic source trees that must flip every verdict to ENFORCED."""
    truncation = '''
MAX = 4096


def boosted_output_cap(agent, requested_cap, n, base=None):
    """Cap for retry n. Compared against the PREVIOUSLY SENT cap."""
    new_cap = min(max(base * (2 ** n), requested_cap or 0), max(32768, anchor * 2))
    if new_cap <= previous_sent_cap:
        return previous_sent_cap   # no growth -> retry is a no-op
    return new_cap


def _retry_truncated_tool_call(st, api_kwargs):
    if st.truncated_tool_call_retries < 4:
        st.truncated_tool_call_retries += 1
        hint = "Use concise arguments: split a large write into several smaller calls."
        append_message(st.messages, {"role": "user", "content": hint})
        return st.done("continue")
    return st.end_turn(site_copy("truncated"), failure=("truncated", True))


def recover_from_truncation(agent, response, finish_reason, retry, **kw):
    """Truncated tool call: retry with a boosted budget, then finalize_turn."""
    finalize_turn(agent, final_response=site_copy("truncated"))
    Turn ended
'''
    validation = '''
from agent.turn_truncation import recover_from_truncation


def _partial_exit(agent, messages, conversation_history, api_call_count, final_response,
                  reason="truncated", retryable=True):
    """Terminal result. Reaches finalize_turn so the turn end is visible."""
    finalize_turn(agent, final_response=final_response)
    Turn ended
    return {"completed": False, "partial": True}


def _recover_invalid_json_args(agent, assistant_message, finish_reason, invalid_json_args, **kw):
    malformed = [tc for tc in tool_calls if coalesce_tool_call_id(tc) in invalid_json_args]
    truncated = any(not (tc.function.arguments or "").rstrip().endswith(("}", "]")) for tc in malformed)
    if truncated:
        return "continue", recover_from_truncation(agent, assistant_message, finish_reason, None)
    return "return", _partial_exit(agent, messages, conversation_history, api_call_count, "x")
'''
    helpers = '''
import ast


def _python_source_errors(code: str):
    """Pre-execution structural check: reject incomplete code before it runs."""
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return [f"SyntaxError at {exc.lineno}: {exc.msg}"]
    return []
'''
    failure_copy = '''
TRUNCATED = "Response truncated due to output length limit"
'''
    return {
        "truncation": truncation,
        "validation": validation,
        "helpers": helpers,
        "failure_copy": failure_copy,
    }


def self_test() -> tuple[int, int, list[str]]:
    """Return (passed, failed, failure_messages)."""
    fails: list[str] = []
    total = [0]

    def ck(name: str, cond: bool) -> None:
        total[0] += 1
        if not cond:
            fails.append(name)

    # --- reverse control 1: the repaired fixture must report ENFORCED -------
    rep = _repaired_fixtures()
    for gid, desc, fn in CHECKS:
        ok, _ = fn(rep)
        ck(f"repaired fixture: {gid} must be ENFORCED (got {'ENFORCED' if ok else 'GAP'})", ok)

    # --- reverse control 2: an empty tree must NOT report ENFORCED ---------
    empty = {"truncation": "", "validation": "", "helpers": "", "failure_copy": ""}
    for gid, desc, fn in CHECKS:
        ok, _ = fn(empty)
        ck(f"empty tree: {gid} must be GAP", not ok)

    # --- reverse control 3: a tree with the keywords renamed must be GAP ----
    renamed = {
        "truncation": "def do_thing():\n    counter += 1\n    return counter\n",
        "validation": "def helper():\n    return None\n",
        "helpers": "def x():\n    pass\n",
        "failure_copy": "TEXT = 'oops'\n",
    }
    for gid, desc, fn in CHECKS:
        ok, _ = fn(renamed)
        ck(f"renamed tree: {gid} must be GAP", not ok)

    # --- reverse control 4: partial fixtures -> only the relevant check flips
    only_c = {
        "truncation": (
            "def boosted_output_cap(agent, requested_cap, n, base=None):\n"
            "    new_cap = base * (2 ** n)\n"
            "    if new_cap <= previous_sent_cap:\n"
            "        return previous_sent_cap\n"
            "    return new_cap\n"
        ),
        "validation": "",
        "helpers": "",
        "failure_copy": "",
    }
    ok_c, _ = check_c_noop_retry_guard(only_c)
    ck("partial fixture C: C must be ENFORCED", ok_c)
    ok_a, _ = check_a_symmetric_recovery(only_c)
    ck("partial fixture C: A must stay GAP", not ok_a)
    ok_b, _ = check_b_actionable_guidance(only_c)
    ck("partial fixture C: B must stay GAP", not ok_b)

    # --- the real local install must produce a full verdict set -------------
    res = audit(DEFAULT_REPO)
    ck("real repo: audit must not error", not res.get("error"))
    ck("real repo: all five checks present", len(res.get("checks", [])) == 5)
    ck("real repo: every check has evidence",
       all(c.get("evidence") for c in res.get("checks", [])))
    ck("real repo: every verdict is ENFORCED or GAP",
       all(c["verdict"] in ("ENFORCED", "GAP") for c in res.get("checks", [])))

    # --- a repo that does not exist must error, not silently pass -----------
    missing = audit("/nonexistent/hermes-agent")
    ck("missing repo: must report an error", bool(missing.get("error")))
    ck("missing repo: must not report any check as ENFORCED",
       not missing.get("checks"))

    passed = total[0] - len(fails)
    return passed, len(fails), fails


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        passed, failed, fails = self_test()
        print(f"self-test: {passed} passed / {failed} failed")
        for f in fails:
            print(f"  FAIL: {f}")
        return 0 if failed == 0 else 1

    res = audit(args.repo)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res))
    return 2 if res.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
