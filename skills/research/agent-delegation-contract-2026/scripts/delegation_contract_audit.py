#!/usr/bin/env python3
"""Delegation-contract audit for a Hermes Agent install.

The output side of a delegation boundary (what the child must return) is
machine-checked by Hermes: ``delegate_task`` takes an ``output_schema``, the
child is told the contract up front, and the parent validates the answer with
one bounded correction retry.

The INPUT side is not. A delegation prompt is a single prose string, so the
things that actually decide what a child is allowed to do -- which files it
may touch, what it must not touch, what it must verify before reporting done,
what it must hand back -- live only as prose the runtime never reads back.

Planes checked
  1. input-contract field   : does the delegation API carry a machine-readable
                               input contract (scope / forbidden / verify)?
  2. scope narrowing        : can a child be given LESS than the parent has,
                               at the scope level and not only the tool level?
  3. declared-vs-allowed    : is there any check that what the child was told
                               to do matches what it was allowed to do?
  4. boundary record        : is there a durable, per-delegation record of
                               what was promised, what was done, what remains?
  5. gate between phases    : is there a verifiable checkpoint that must pass
                               before the next stage of a multi-step job runs?

Every finding is read from the real install, so the report reflects the
install, not the paper.

Usage:
    python3 delegation_contract_audit.py [--hermes-home DIR] [--state-db PATH]
                                         [--json] [--quiet]

Exit codes:
    0  audit ran; every plane is ENFORCED
    1  at least one plane is ABSENT / INFORMATIONAL / PARTIAL (a real gap)
    2  the audit could not run (install not found)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

ENFORCED = "ENFORCED"
INFORMATIONAL = "INFORMATIONAL"
PARTIAL = "PARTIAL"
ABSENT = "ABSENT"
UNKNOWN = "UNKNOWN"

PLANE_ORDER = [
    ("input-contract", "Input-contract field"),
    ("scope-narrowing", "Scope narrowing"),
    ("declared-vs-allowed", "Declared-vs-allowed check"),
    ("boundary-record", "Durable boundary record"),
    ("gate-between-phases", "Gate between stages"),
]


# ── helpers ──────────────────────────────────────────────────────────────────
def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _find_hermes_home(explicit: str | None) -> Path:
    """Locate the Hermes CODE tree (the repo holding agent/ and tools/).

    HERMES_HOME points at the profile root (~/.hermes), which holds state.db,
    skills/ and cron/ -- not the code. The code lives at $HERMES_HOME/hermes-agent.
    """
    if explicit:
        p = Path(explicit).expanduser()
        if (p / "agent").is_dir() or (p / "tools").is_dir():
            return p
        if (p / "hermes-agent").is_dir():
            return p / "hermes-agent"
        return Path("/nonexistent")
    env = os.environ.get("HERMES_HOME")
    roots = [Path(env)] if env else []
    roots += [Path.home() / ".hermes", Path("/opt/hermes")]
    for root in roots:
        if not root.is_dir():
            continue
        for cand in (root / "hermes-agent", root / "agent", root):
            if (cand / "agent").is_dir() and (cand / "tools").is_dir():
                return cand
    return Path("/nonexistent")


def _profile_root(code_home: Path) -> Path:
    """The profile root that holds state.db / cron / skills for this install."""
    env = os.environ.get("HERMES_HOME")
    if env and Path(env).is_dir():
        return Path(env)
    if code_home.name == "hermes-agent" and code_home.parent.is_dir():
        return code_home.parent
    return code_home


# ── plane 1: is there a machine-readable INPUT contract? ─────────────────────
def plane_input_contract(home: Path) -> tuple[str, str]:
    """The delegation task schema is the contract surface. Look for an input
    contract field (scope/forbidden/allowed paths/verification) next to the
    output contract."""
    tool_files = list(home.rglob("delegate_task_tool.py"))
    if not tool_files:
        return UNKNOWN, "delegate_task_tool.py not found"
    src = "\n".join(_read(p) for p in tool_files)

    # the output contract exists?
    has_output = bool(re.search(r'"output_schema"', src))
    if not has_output:
        return ABSENT, "no output_schema field either; delegation has no contract surface at all"

    # an input contract would look like these parameter names
    input_markers = {
        "allowed_paths": r'"allowed_paths"',
        "forbidden_paths": r'"forbidden_paths"',
        "scope": r'"scope"\s*:',
        "constraints": r'"constraints"\s*:',
        "must_not": r'"must_not"',
        "verification": r'"verification"\s*:',
        "deliverables": r'"deliverables"',
    }
    found = [k for k, pat in input_markers.items() if re.search(pat, src)]
    # An input contract is ENFORCED only when it is a single contract OBJECT
    # carrying the scope, the forbidden targets AND the verification duty --
    # a lone "scope" field is not a contract.
    has_scope = bool(re.search(r'"scope"\s*:', src))
    has_forbidden = bool(re.search(r'"(forbidden_paths|must_not)"\s*:', src))
    has_verify = bool(re.search(r'"verification"\s*:', src))
    if has_scope and has_forbidden and has_verify:
        return ENFORCED, (
            "the delegation schema carries an input contract object with scope, "
            f"forbidden targets and a verification obligation (fields: {found})"
        )
    if found:
        return PARTIAL, (
            f"input-contract-ish fields present but not a complete contract: {found} "
            "(a contract needs scope + forbidden targets + verification together)"
        )
    return ABSENT, (
        "output contract exists (output_schema) but there is NO input contract field: "
        "the child's scope, forbidden targets, and verification obligation are prose only"
    )


# ── plane 2: scope narrowing beyond the tool level ──────────────────────────
def plane_scope_narrowing(home: Path) -> tuple[str, str]:
    """Tool-level narrowing exists (toolsets). Scope-level narrowing means the
    delegation API lets the parent say what the child may operate on."""
    ts = home / "agent" / "subagents" / "toolsets.py"
    src = _read(ts)
    if not src:
        ts2 = list(home.rglob("subagents/toolsets.py"))
        src = _read(ts2[0]) if ts2 else ""
    if not src:
        return UNKNOWN, "subagents/toolsets.py not found"
    tool_narrowing = bool(re.search(r"DELEGATE_BLOCKED_TOOLS|_resolve_child_toolsets|_strip_blocked_tools", src))

    # scope-level narrowing would appear in the delegation schema as a path/scope constraint
    tool_files = list(home.rglob("delegate_task_tool.py"))
    dsrc = "\n".join(_read(p) for p in tool_files)
    scope_field = bool(re.search(r'"(allowed_paths|forbidden_paths|scope|write_scope)"', dsrc))

    if scope_field:
        return ENFORCED, "delegation carries an explicit scope field"
    if tool_narrowing:
        return PARTIAL, (
            "tool-level narrowing is enforced (child toolset resolution / blocked tools) "
            "but there is NO scope-level narrowing: a child can be given fewer TOOLS, "
            "never a smaller set of PATHS to work on"
        )
    return ABSENT, "no narrowing mechanism found"


# ── plane 3: declared-vs-allowed check ──────────────────────────────────────
def plane_declared_vs_allowed(home: Path) -> tuple[str, str]:
    """Does anything compare what the child was PROMISED against what it was
    ALLOWED to do? Search the whole runtime for such a comparison."""
    subs = home / "agent" / "subagents"
    if not subs.is_dir():
        subs = next(iter(home.rglob("subagents")), None)
        if subs is None:
            return UNKNOWN, "subagents package not found"
    blobs = []
    for p in subs.rglob("*.py"):
        blobs.append(_read(p))
    src = "\n".join(blobs)

    # A check would compare a declared scope against what the child actually
    # touched. Require BOTH sides of the comparison to be present near each
    # other: a declared-scope term, an actual-side term (touched/written/...),
    # and a comparison verb. One side alone is not a check.
    scope_side = re.compile(
        r"(declared|forbidden|allowed)[_\s]?(scope|paths?|targets?|files?)", re.IGNORECASE)
    actual_side = re.compile(
        r"(actual|touched|written|modified|accessed|visited)", re.IGNORECASE)
    verb = re.compile(r"(verif|check|compare|match|enforce|violation|assert)", re.IGNORECASE)

    comparison_found = False
    for m in scope_side.finditer(src):
        window = src[max(0, m.start() - 160): m.end() + 320]
        if actual_side.search(window) and verb.search(window):
            comparison_found = True
            break
    if comparison_found:
        return ENFORCED, "a declared-vs-allowed comparison exists in the subagent runtime"
    # weaker: the runtime checks tool use, not declared scope
    if "DELEGATE_BLOCKED_TOOLS" in src:
        return INFORMATIONAL, (
            "the runtime enforces the TOOL boundary only; nothing compares the child's "
            "declared scope against what it actually touched"
        )
    return ABSENT, "no declared-vs-allowed comparison found in the subagent runtime"


# ── plane 4: durable boundary record ────────────────────────────────────────
def plane_boundary_record(home: Path) -> tuple[str, str]:
    """There must be a durable record of a delegation: what was promised, what
    was done, what remains. Hermes keeps receipts and dispatch receipts; do
    they carry the INPUT side?"""
    subs = next(iter(home.rglob("subagents")), None)
    if subs is None:
        return UNKNOWN, "subagents package not found"
    receipts = _read(subs / "receipts.py")
    dispatch = _read(subs / "dispatch_receipts.py")

    has_receipts = bool(receipts or dispatch)
    # what the receipts actually record: tool calls and their exit codes
    records_actions = bool(re.search(r"exit code|tool_calls|command|argv", receipts))
    # Do they record what the child was PROMISED (the delegated scope/contract)?
    #
    # A payload DIGEST is NOT enough: dispatch_receipts.py stores
    # "a digest of the spawn payload ... never stored raw". A digest proves
    # "same payload on resend", it does not record what was promised, so it
    # cannot answer "what scope was this child given?". Only the raw
    # delegated content (goal/context/scope fields) stored verbatim counts.
    stores_raw_content = bool(re.search(
        r"['\"]?(delegated_scope|delegated_goal|delegated_context|scope_constraints|"
        r"declared_scope|delegation_contract)['\"]?\s*[:=]",
        receipts + dispatch))
    digest_only = bool(re.search(r"payload_digest|_digest\(", dispatch))

    if not has_receipts:
        return ABSENT, "no delegation receipt at all"
    if stores_raw_content:
        return ENFORCED, "a durable delegation record stores the delegated scope/contract verbatim"
    if digest_only:
        return INFORMATIONAL, (
            "a durable record exists and pins the payload by DIGEST only "
            "(dispatch_receipts stores a hash of the spawn payload, never the raw "
            "content) -- it proves 'same payload on resend' but does not record "
            "what scope/contract the child was actually given"
        )
    if records_actions:
        return INFORMATIONAL, (
            "a durable record exists but it captures only what the child RAN "
            "(commands, exit codes); the delegated scope/contract it was given "
            "is not part of the record"
        )
    return ABSENT, "no boundary record"


# ── plane 5: gate between stages ────────────────────────────────────────────
def plane_gate_between(code_home: Path, profile: Path) -> tuple[str, str]:
    """A gate is a verifiable checkpoint between stages of a multi-step job.

    Look for stage/gate machinery in the delegation + cron runtime. The search
    must NOT match unrelated files: 'gateway_state.json' contains the substring
    'gate' but is not a gate artifact, so gate files are matched by name
    exactly (gate.json / stage_*.json / *.gate.json), never by substring.
    """
    signals = {
        "gate files": [],
        "stage/gate code": [],
    }
    # exact-name gate artifacts, in the profile and the code tree
    for root in (profile, code_home):
        if not root.is_dir():
            continue
        for pat in ("gate.json", "*.gate.json", "stage_*.json", "gates.json"):
            try:
                signals["gate files"] += [str(p) for p in root.rglob(pat)
                                         if ".git" not in p.parts and "backups" not in p.parts]
            except OSError:
                pass

    # does the runtime implement stage/gate transitions?
    for root in (code_home / "agent" / "subagents", profile / "cron"):
        if not root.is_dir():
            continue
        for p in list(root.rglob("*.py"))[:400]:
            t = _read(p)
            if re.search(r"\bgate\b", t, re.IGNORECASE) and re.search(r"stage|phase|step", t, re.IGNORECASE):
                signals["stage/gate code"].append(str(p))

    if signals["gate files"]:
        return ENFORCED, f"gate artifacts present: {signals['gate files'][:3]}"
    if signals["stage/gate code"]:
        return PARTIAL, (
            "stage/gate vocabulary exists in the runtime "
            f"({len(signals['stage/gate code'])} files, e.g. {signals['stage/gate code'][0]}) "
            "but there is no machine-checked gate artifact and no gate between "
            "stages of a delegated multi-step job"
        )
    return ABSENT, (
        "no gate between stages: a multi-step job runs step N+1 because step N's "
        "tool call returned, not because a declared checkpoint was verified"
    )


# ── local evidence: how do real delegation prompts look? ─────────────────────
CONTRACT_MARKERS = {
    "scope/forbidden": re.compile(
        r"(forbidden|allowed_paths|forbidden_paths|must not (?:touch|modify|read|edit)|"
        r"do not (?:touch|modify|edit|read)|不要(?:修改|碰|动|改)|禁止(?:修改|碰|改))", re.I),
    "path allowlist": re.compile(r"(glob|allowed_paths|forbidden_paths|file_glob|\*\.\*)", re.I),
    "verify-before-done": re.compile(r"(verif\w+|assert|tests? must pass|checklist|检查清单|门禁)", re.I),
    "handoff record": re.compile(r"(handoff|hand-?off|交接|交班)", re.I),
    "phase/gate": re.compile(r"(phase\s*\d|gate\s*\d|阶段\s*\d|门禁)", re.I),
    "contract owner": re.compile(r"(contract owner|single owner|shared contract|契约归属)", re.I),
}


def local_evidence(state_db: Path) -> dict:
    """Measure the real delegation population on THIS machine."""
    out = {"available": False}
    if not state_db.exists():
        out["reason"] = f"state.db not found at {state_db}"
        return out
    try:
        con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
        cur = con.cursor()
        cur.execute("SELECT id FROM sessions WHERE source='subagent'")
        ids = [r[0] for r in cur.fetchall()]
        if not ids:
            out["reason"] = "no subagent sessions in state.db"
            con.close()
            return out
        ph = ",".join("?" * len(ids))
        cur.execute(
            f"SELECT session_id, content FROM messages WHERE session_id IN ({ph}) AND role='user' ORDER BY id",
            ids,
        )
        firsts = {}
        for sid, content in cur.fetchall():
            if sid not in firsts and content:
                firsts[sid] = content
        cur.execute(
            "SELECT COUNT(*) FROM messages WHERE tool_calls LIKE '%output_schema%'")
        os_mentions = cur.fetchone()[0]
        con.close()

        n = len(firsts)
        hits = {k: sum(1 for t in firsts.values() if pat.search(t or "")) for k, pat in CONTRACT_MARKERS.items()}
        out.update({
            "available": True,
            "delegations": n,
            "prompt_chars_mean": round(sum(len(t or "") for t in firsts.values()) / max(n, 1)),
            "output_schema_mentions_in_db": os_mentions,
            "contract_marker_hits": hits,
            "contract_marker_pct": {k: round(100 * v / max(n, 1), 1) for k, v in hits.items()},
        })
    except Exception as exc:  # pragma: no cover
        out["reason"] = f"probe failed: {exc}"
    return out


# ── main ─────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hermes-home", default=None)
    ap.add_argument("--state-db", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    home = _find_hermes_home(args.hermes_home)
    if not (home / "agent").is_dir() and not (home / "tools").is_dir():
        print(f"ERROR: Hermes install not found (looked at {home})", file=sys.stderr)
        return 2

    profile = _profile_root(home)
    state_db = Path(args.state_db).expanduser() if args.state_db else profile / "state.db"
    if not state_db.exists():
        alt = Path.home() / ".hermes" / "state.db"
        state_db = alt if alt.exists() else state_db

    probes = {
        "input-contract": plane_input_contract,
        "scope-narrowing": plane_scope_narrowing,
        "declared-vs-allowed": plane_declared_vs_allowed,
        "boundary-record": plane_boundary_record,
    }
    planes = []
    for key, label in PLANE_ORDER:
        if key == "gate-between-phases":
            continue
        fn = probes[key]
        try:
            verdict, detail = fn(home)
        except Exception as exc:
            verdict, detail = UNKNOWN, f"probe error: {exc}"
        planes.append({"plane": key, "label": label, "verdict": verdict, "detail": detail})

    try:
        verdict, detail = plane_gate_between(home, profile)
    except Exception as exc:
        verdict, detail = UNKNOWN, f"probe error: {exc}"
    planes.append({"plane": "gate-between-phases", "label": "Gate between stages",
                   "verdict": verdict, "detail": detail})

    evidence = local_evidence(state_db)
    gaps = [p for p in planes if p["verdict"] != ENFORCED]

    if args.json:
        print(json.dumps({
            "hermes_home": str(home),
            "state_db": str(state_db),
            "planes": planes,
            "local_evidence": evidence,
            "gap_count": len(gaps),
        }, ensure_ascii=False, indent=2))
        return 1 if gaps else 0

    if not args.quiet:
        print("Delegation-contract audit")
        print(f"  install : {home}")
        print(f"  state.db: {state_db}")
        print()
        for p in planes:
            mark = "OK  " if p["verdict"] == ENFORCED else "GAP "
            print(f"  [{mark}] {p['label']}: {p['verdict']}")
            print(f"         {p['detail']}")
        print()
        if evidence.get("available"):
            print(f"  local delegations measured: {evidence['delegations']}")
            print(f"  mean delegation prompt: {evidence['prompt_chars_mean']} chars")
            for k, pct in evidence["contract_marker_pct"].items():
                print(f"    prompt carries {k}: {pct}%")
        else:
            print(f"  local evidence unavailable: {evidence.get('reason')}")
        print()
        print(f"  gap planes: {len(gaps)}/{len(planes)}")
    else:
        print(f"{len(gaps)}/{len(planes)} gap planes")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main())
