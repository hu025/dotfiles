#!/usr/bin/env python3
"""Self-test for delegation_contract_audit.py.

Acceptance rule (from the autonomous-self-improvement skill): a probe that only
runs against the real install can never find its own bugs. So this test builds
a SYNTHETIC install that implements every plane and asserts the auditor
reports all planes ENFORCED there -- and asserts it still reports gaps on the
real install.

Run:  python3 test_delegation_contract_audit.py
Exit: 0 = all assertions passed, 1 = a failure (the auditor is broken)
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT = HERE / "delegation_contract_audit.py"


def build_fake_install(root: Path) -> Path:
    """A synthetic Hermes install where every delegation-contract plane exists."""
    code = root / "hermes-agent"
    (code / "agent" / "subagents").mkdir(parents=True, exist_ok=True)
    (code / "tools").mkdir(parents=True, exist_ok=True)
    profile = root / "profile"
    (profile / "cron").mkdir(parents=True, exist_ok=True)

    # plane 1 + 2: the delegation schema carries an input contract with scope fields
    (code / "tools" / "delegate_task_tool.py").write_text(
        'DELEGATE_TASK_SCHEMA = {"parameters": {"properties": {\n'
        '    "output_schema": {"type": "object"},\n'
        '    "allowed_paths": {"type": "array"},\n'
        '    "forbidden_paths": {"type": "array"},\n'
        '    "scope": {"type": "object"},\n'
        '    "constraints": {"type": "object"},\n'
        '    "verification": {"type": "object"},\n'
        '    "must_not": {"type": "array"},\n'
        '    "deliverables": {"type": "array"},\n'
        '}}}\n',
        encoding="utf-8",
    )

    # plane 2: tool-level narrowing
    (code / "agent" / "subagents" / "toolsets.py").write_text(
        "DELEGATE_BLOCKED_TOOLS = frozenset(['delegate_task'])\n"
        "def _resolve_child_toolsets(*a, **k): ...\n"
        "def _strip_blocked_tools(*a, **k): ...\n",
        encoding="utf-8",
    )

    # plane 3: a declared-vs-allowed comparison -- needs a DECLARED side, an
    # ACTUAL side and a comparison verb within the same window.
    # plane 4: the delegated scope is stored verbatim in the record
    (code / "agent" / "subagents" / "receipts.py").write_text(
        "def record(d):\n"
        "    # stores the declared scope verbatim\n"
        "    return {'exit_code': d.get('code'), 'declared_scope': d.get('scope')}\n"
        "def check_scope(declared_scope, touched_paths):\n"
        "    # compare the declared scope against what was actually touched\n"
        "    return not (set(touched_paths) - set(declared_scope.get('allowed_paths', [])))\n",
        encoding="utf-8",
    )
    (code / "agent" / "subagents" / "dispatch_receipts.py").write_text(
        "def _digest(*p): ...\n"
        "def save(rec):\n"
        "    rec['delegated_scope'] = rec.get('scope')\n"
        "    return rec\n",
        encoding="utf-8",
    )

    # plane 5: a real gate artifact
    (profile / "cron" / "gate.json").write_text('{"stage": 1, "checks": []}', encoding="utf-8")
    return code


def run_audit(code: Path, profile: Path, state_db: str | None) -> dict:
    cmd = [sys.executable, str(AUDIT), "--hermes-home", str(code), "--json"]
    if state_db:
        cmd += ["--state-db", state_db]
    env = {"HERMES_HOME": str(profile), "PATH": "/usr/bin:/bin"}
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        print("AUDIT STDOUT WAS NOT JSON:\n", p.stdout[:2000], "\nSTDERR:\n", p.stderr[:2000])
        raise


def main() -> int:
    failures = []

    def check(name, cond, detail=""):
        if cond:
            print(f"  PASS  {name}")
        else:
            print(f"  FAIL  {name}  {detail}")
            failures.append(name)

    print("== case 1: synthetic install with all planes implemented ==")
    tmp = Path(tempfile.mkdtemp(prefix="delegaudit-"))
    try:
        code = build_fake_install(tmp)
        profile = tmp / "profile"
        res = run_audit(code, profile, None)
        verdicts = {p["plane"]: p["verdict"] for p in res["planes"]}
        for plane, verdict in verdicts.items():
            check(f"synthetic {plane} == ENFORCED", verdict == "ENFORCED", f"got {verdict}")
        check("synthetic gap_count == 0", res["gap_count"] == 0, f"got {res['gap_count']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("== case 2: real install must still report gaps (no rubber stamp) ==")
    real_code = Path.home() / ".hermes" / "hermes-agent"
    real_profile = Path.home() / ".hermes"
    if real_code.is_dir():
        res2 = run_audit(real_code, real_profile, str(real_profile / "state.db"))
        verdicts2 = {p["plane"]: p["verdict"] for p in res2["planes"]}
        check("real install reports >=1 gap", res2["gap_count"] >= 1, f"got {res2['gap_count']}")
        check("real input-contract is ABSENT",
              verdicts2.get("input-contract") == "ABSENT", f"got {verdicts2.get('input-contract')}")
        check("real local evidence measured 39 delegations",
              res2["local_evidence"].get("delegations") == 39,
              f"got {res2['local_evidence'].get('delegations')}")
        check("real boundary-record is not ENFORCED (digest-only)",
              verdicts2.get("boundary-record") != "ENFORCED",
              f"got {verdicts2.get('boundary-record')}")
    else:
        print("  SKIP  real install not present")

    print()
    if failures:
        print(f"FAILED: {len(failures)} assertion(s): {failures}")
        return 1
    print("ALL ASSERTIONS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
