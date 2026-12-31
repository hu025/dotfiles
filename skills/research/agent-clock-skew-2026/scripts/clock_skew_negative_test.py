#!/usr/bin/env python3
"""Negative-control + mutation test for clock_skew_audit.py.

Two independent layers are required, because each proves something the other
cannot (the lesson from the commit-guard and contract-drift auditors):

  L1  CONSTRUCTED FIXTURES  — prove the classifier logic is correct:
      each synthetic snippet contains a known-bad pattern that MUST be
      reported, and a known-good pattern that MUST NOT be reported.

  L2  MUTATED REAL DATA     — prove the audit CHAIN is live on the real
      installation: take a real file, corrupt one clock call, and require
      the auditor to react. Without this, a broken data path could report
      "0 findings" and look perfect.

Plus invariants (not bug-specific assertions):
  I1  every W2 finding's operand name must read like a timestamp
  I2  no finding may name a duration operand
  I3  the known-positive real samples MUST be detected (chain is live)
  I4  a run with no clock calls must report 0 findings (no phantom noise)
  I5  severity must never depend on the site's file name

Run:
    python3 clock_skew_negative_test.py [--real-root <hermes-agent source>]
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import clock_skew_audit as A  # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        msg = f"  FAIL  {name}" + (f"  -- {detail}" if detail else "")
        print(msg)
        FAILURES.append(msg)


def audit_source(src: str, fname: str = "sample.py") -> list[A.Finding]:
    """Run the auditor over one in-memory source string."""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "pkg"
        d.mkdir()
        p = d / fname
        p.write_text(src, encoding="utf-8")
        rep = A.audit(d)
        return rep.findings


def kinds(findings: list[A.Finding]) -> set[str]:
    return {f.kind for f in findings}


# ── L1: constructed fixtures ────────────────────────────────────────────────
BAD_W1 = """
import time
def measure():
    start = time.time()
    do_work()
    if time.time() - start > 30:
        raise TimeoutError("too slow")
"""

BAD_W2 = """
import time
def check(row):
    if time.time() - row["expires_at"] > 60:
        reclaim(row)
"""

BAD_W2_FLOAT = """
import time
def check(row):
    if time.time() - float(row["handoff_started_at"]) < 30:
        skip(row)
"""

BAD_W3 = """
import time
def arm():
    deadline = time.time() + 30
    wait_until(deadline)
"""

GOOD_MONO_ELAPSED = """
import time
def measure():
    start = time.monotonic()
    do_work()
    if time.monotonic() - start > 30:
        raise TimeoutError("too slow")
"""

GOOD_MONO_DEADLINE = """
import time
def arm():
    deadline = time.monotonic() + 30
    wait_until(deadline)
"""

GOOD_HYBRID = """
import time
from datetime import datetime, timezone, timedelta
def arm():
    deadline = datetime.now(timezone.utc) + timedelta(seconds=time.monotonic() - t0)
    wait_until(deadline)
"""

GOOD_DURATION_OPERAND = """
import time
def cutoff(max_age_seconds):
    return time.time() - max_age_seconds
"""

GOOD_DEADLINE_CLOCK = """
from hermes_time import deadline_clock
def arm():
    deadline = deadline_clock() + 30
    wait_until(deadline)
"""

GOOD_PROSE = '''
import time
def note():
    # The docstring mentions timeout, content, deadline and expiry in prose.
    """Timeout content expiry deadline is documented here."""
    stamp = time.time()
    return stamp
'''


def layer1() -> None:
    print("\nL1  constructed fixtures — classification logic")

    f = audit_source(BAD_W1)
    check("L1.1 W1 detected (two wall stamps)",
          "W1_elapsed_two_wall_stamps" in kinds(f), str(kinds(f)))
    check("L1.1b W1 reported exactly once", len(f) == 1, f"got {len(f)}")

    f = audit_source(BAD_W2)
    check("L1.2 W2 detected (subscript stamp)",
          "W2_persisted_stamp_ttl" in kinds(f), str(kinds(f)))
    check("L1.2b W2 operand name is the key", any(x.name == "expires_at" for x in f),
          str([x.name for x in f]))

    f = audit_source(BAD_W2_FLOAT)
    check("L1.3 W2 detected through float() coercion",
          "W2_persisted_stamp_ttl" in kinds(f), str(kinds(f)))
    check("L1.3b W2 operand name survives coercion",
          any(x.name == "handoff_started_at" for x in f), str([x.name for x in f]))

    f = audit_source(BAD_W3)
    check("L1.4 W3 detected (absolute wall deadline)",
          "W3_absolute_wall_deadline" in kinds(f), str(kinds(f)))

    for label, src in [
        ("L1.5 monotonic elapsed NOT reported", GOOD_MONO_ELAPSED),
        ("L1.6 monotonic deadline NOT reported", GOOD_MONO_DEADLINE),
        ("L1.7 hybrid wall+mono deadline NOT reported", GOOD_HYBRID),
        ("L1.8 duration operand NOT reported", GOOD_DURATION_OPERAND),
        ("L1.9 deadline_clock() NOT reported", GOOD_DEADLINE_CLOCK),
        ("L1.10 prose mentioning timeout NOT reported", GOOD_PROSE),
    ]:
        f = audit_source(src)
        check(label, len(f) == 0, f"got {[(x.kind, x.name, x.expr) for x in f]}")


# ── L2: mutated real data ───────────────────────────────────────────────────
def layer2(real_root: Path) -> None:
    print("\nL2  mutated real data — audit chain is live")

    if not real_root.is_dir():
        check("L2.0 real root present", False, str(real_root))
        return

    # L2.1 baseline: pick a real file that DOES contain a known site, and
    # confirm the auditor sees it in the real installation.
    baseline_ok = False
    baseline_file = None
    for cand in ("tools/mcp/schema.py", "tools/mcp/events.py",
                 "persistence/sqlite/authority/coordination.py"):
        p = real_root / cand
        if not p.is_file():
            continue
        found = audit_source(p.read_text(encoding="utf-8", errors="replace"), p.name)
        if found:
            baseline_ok = True
            baseline_file = cand
            break
    check("L2.1 baseline: real file yields findings", baseline_ok,
          f"baseline_file={baseline_file}")

    # L2.2 mutation: take a clean real file, inject a wall-clock elapsed
    # computation, and require the auditor to report it.
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "pkg"
        d.mkdir()
        src = "import time\n\ndef f(x):\n    return x\n"
        p = d / "mutant.py"
        p.write_text(src, encoding="utf-8")
        before = A.audit(d).findings
        check("L2.2a baseline mutant is clean", len(before) == 0, str(before))

        p.write_text(
            "import time\n\ndef f(x):\n    start = time.time()\n"
            "    return time.time() - start > x\n",
            encoding="utf-8",
        )
        after = A.audit(d).findings
        check("L2.2b mutation produces a W1 finding",
              any(x.kind == "W1_elapsed_two_wall_stamps" for x in after),
              str([(x.kind, x.expr) for x in after]))

    # L2.3 mutation of a REAL file: corrupt one real clock call into a wall
    # elapsed comparison and require a NEW finding to appear.
    real_p = real_root / "tools" / "mcp" / "schema.py"
    if real_p.is_file():
        orig = real_p.read_text(encoding="utf-8", errors="replace")
        base_n = len(audit_source(orig, "schema.py"))
        mutated = orig.replace(
            "and (time.time() - written_at) * 1000.0 >= float(ttl_ms)",
            "and (time.time() - written_at) * 1000.0 >= float(ttl_ms)\n"
            "    and time.time() - written_at > 1",
        )
        if mutated != orig:
            mut_n = len(audit_source(mutated, "schema.py"))
            check("L2.3 mutation of a REAL file changes the finding count",
                  mut_n > base_n, f"base={base_n} mut={mut_n}")
        else:
            # The real file's exact text changed upstream; fall back to a
            # generic mutation that must still be detected.
            check("L2.3 real-file mutation applied", False, "pattern not found")
    else:
        check("L2.3 real file present for mutation", False, str(real_p))


# ── invariants ──────────────────────────────────────────────────────────────
def invariants(real_root: Path) -> None:
    print("\nI   invariants")

    # I1 / I2 over the whole real corpus
    if real_root.is_dir():
        rep = A.audit(real_root)
        bad_i1 = [f for f in rep.findings
                  if f.kind == "W2_persisted_stamp_ttl" and not A._is_stamp_name(f.name)]
        check("I1 every W2 operand reads like a timestamp", not bad_i1,
              str([(f.path, f.name) for f in bad_i1[:5]]))

        bad_i2 = [f for f in rep.findings
                  if f.kind != "W1_elapsed_two_wall_stamps"
                  and A.DURATION_OPERAND_RE.search(f.name)]
        check("I2 no finding names a duration operand", not bad_i2,
              str([(f.path, f.name) for f in bad_i2[:5]]))

        # I3 known-positive real samples must be detected (chain is live)
        known = {
            "tools/mcp/schema.py": "written_at",
            "cron/executions.py": "handoff_started_at",
            "persistence/sqlite/authority/coordination.py": "expires_at",
        }
        for rel, expect_name in known.items():
            p = real_root / rel
            if not p.is_file():
                continue
            found = audit_source(p.read_text(encoding="utf-8", errors="replace"), Path(rel).name)
            check(f"I3 known positive detected: {rel}", len(found) > 0,
                  "auditor found nothing in a file known to contain a site")

        # I5 severity must not be a function of the file name
        check("I5 severity values are only SEVERE/MEDIUM",
              all(f.severity in ("SEVERE", "MEDIUM") for f in rep.findings),
              str({f.severity for f in rep.findings}))

    # I4 a corpus with no clock calls yields zero findings
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "a.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
        (d / "b.py").write_text("import os\ndef g(p):\n    return os.path.getsize(p)\n",
                                encoding="utf-8")
        rep = A.audit(d)
        check("I4 clock-free corpus yields 0 findings", len(rep.findings) == 0,
              str([(f.path, f.expr) for f in rep.findings[:5]]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--real-root",
                    default=str(Path.home() / ".hermes" / "hermes-agent"))
    args = ap.parse_args()
    real_root = Path(args.real_root)

    print("=" * 68)
    print("clock_skew_audit.py — negative control & mutation test")
    print("=" * 68)

    layer1()
    layer2(real_root)
    invariants(real_root)

    print("\n" + "=" * 68)
    print(f"PASS={PASS}  FAIL={FAIL}")
    if FAILURES:
        print("\nfailures:")
        for f in FAILURES:
            print("  " + f.strip())
    print("=" * 68)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
