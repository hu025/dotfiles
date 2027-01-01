#!/usr/bin/env python3
"""Negative control for retention_economics_audit.py.

An auditor that reports 0 findings on a broken box and 4 findings on a
healthy box is indistinguishable from one that always says "fine".  This
control proves three separate things:

  1. LOGIC   -- constructed fixtures with a hand-computed answer must be
                reproduced exactly (the classification is right).
  2. CHAIN   -- the real installation must be shown to REACH the data: a
                known-true fixture must be detected (the reading path works).
  3. MUTATION-- mutating the real data must flip the result, and restoring it
                must flip it back (the finding is caused by the data, not by
                the auditor).

Plus general invariants that are not tied to any one known bug:
  INV-1  reference-counted reclaim MUST NOT exceed the naive row-count share
  INV-2  a prompt referenced only through sessions.tool_names MUST NOT be
         counted as an orphan (the phantom-orphan trap)
  INV-3  zero/empty input must not crash and must report zero, not a
         fabricated large number
  INV-4  every finding must carry a non-empty detail string

Run:
    python3 retention_economics_audit_negative_test.py
Exit code 0 = all controls passed, 1 = at least one failed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT = HERE / "retention_economics_audit.py"

spec = importlib.util.spec_from_file_location("rea", AUDIT)
if spec is None or spec.loader is None:
    print("FATAL: cannot import audit module")
    sys.exit(1)
rea = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rea)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                         ("  -- " + detail) if detail else ""))
    return bool(ok)


# --------------------------------------------------------------------------
# fixture builder
# --------------------------------------------------------------------------

def build_fixture(root: Path, *, sessions, prompts, auto_prune=False,
                  ckpt_auto_prune=False, retention_days=90):
    """Create a minimal but structurally faithful ~/.hermes fixture.

    sessions: list of dicts {id, age_days, sph (prompt hash), tn (tool_names hash)}
    prompts:  list of dicts {hash, text}
    """
    root.mkdir(parents=True, exist_ok=True)
    db = root / "state.db"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT)")
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL, ended_at REAL, "
        "source TEXT, archived INTEGER, system_prompt_hash TEXT, tool_names TEXT)"
    )
    now = time.time()
    for p in prompts:
        conn.execute("INSERT INTO system_prompts (hash, prompt) VALUES (?,?)",
                     (p["hash"], p["text"]))
    for s in sessions:
        started = now - s["age_days"] * 86400
        conn.execute(
            "INSERT INTO sessions (id, started_at, ended_at, source, archived, "
            "system_prompt_hash, tool_names) VALUES (?,?,?,?,?,?,?)",
            (s["id"], started, started, "test", 0, s.get("sph"), s.get("tn")),
        )
    conn.commit()
    conn.close()

    (root / "config.yaml").write_text(
        "sessions:\n"
        "  auto_prune: %s\n"
        "  retention_days: %d\n"
        "  min_interval_hours: 24\n"
        "  vacuum_after_prune: true\n"
        "checkpoints:\n"
        "  auto_prune: %s\n"
        "  retention_days: 7\n"
        "  max_snapshots: 50\n" % (str(auto_prune).lower(), retention_days,
                                  str(ckpt_auto_prune).lower()),
        encoding="utf-8",
    )
    return root


def run_audit(root: Path, retention_days=90):
    argv = ["--root", str(root), "--json", "--retention-days", str(retention_days)]
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rea.main(argv)
    return json.loads(buf.getvalue())


def finding(report, cid):
    for f in report["findings"]:
        if f["id"] == cid:
            return f
    return None


# --------------------------------------------------------------------------
# 1. LOGIC -- constructed fixtures with hand-computed answers
# --------------------------------------------------------------------------

def test_logic():
    tmp = Path(tempfile.mkdtemp(prefix="rea-logic-"))
    try:
        # Fixture L1: 10 sessions, all old (>90d), pointing at 3 distinct prompts.
        #   sessions: s1,s2 -> p1 ; s3,s4 -> p2 ; s5..s10 -> p3
        #   ALL referrers are old -> ALL 3 prompts reclaimable.
        #   prompt text sizes chosen so the byte total is unambiguous.
        sessions = []
        for i in range(2):
            sessions.append({"id": "s%d" % i, "age_days": 200, "sph": "p1"})
        for i in range(2, 4):
            sessions.append({"id": "s%d" % i, "age_days": 200, "sph": "p2"})
        for i in range(4, 10):
            sessions.append({"id": "s%d" % i, "age_days": 200, "sph": "p3"})
        prompts = [
            {"hash": "p1", "text": "A" * 1000},
            {"hash": "p2", "text": "B" * 2000},
            {"hash": "p3", "text": "C" * 3000},
        ]
        root = build_fixture(tmp / "L1", sessions=sessions, prompts=prompts)
        rep = run_audit(root)
        s = rep["summary"]
        check("L1 all-old fixture: reclaim = 3 prompts / 6000 bytes",
              s["reclaimable_now_prompts"] == 3 and s["reclaimable_now_bytes"] == 6000,
              "got %d prompts / %d bytes" % (s["reclaimable_now_prompts"],
                                             s["reclaimable_now_bytes"]))

        # Fixture L2: p1 referenced by an OLD and a NEW session -> NOT reclaimable.
        #              p2 referenced only by old sessions -> reclaimable.
        sessions = [
            {"id": "old", "age_days": 200, "sph": "p1"},
            {"id": "new", "age_days": 1, "sph": "p1"},
            {"id": "o2", "age_days": 200, "sph": "p2"},
            {"id": "o3", "age_days": 200, "sph": "p2"},
        ]
        prompts = [{"hash": "p1", "text": "A" * 1000},
                   {"hash": "p2", "text": "B" * 2000}]
        root = build_fixture(tmp / "L2", sessions=sessions, prompts=prompts)
        rep = run_audit(root)
        s = rep["summary"]
        check("L2 shared-with-new-session fixture: reclaim = 1 prompt / 2000 bytes",
              s["reclaimable_now_prompts"] == 1 and s["reclaimable_now_bytes"] == 2000,
              "got %d prompts / %d bytes" % (s["reclaimable_now_prompts"],
                                             s["reclaimable_now_bytes"]))

        # Fixture L3: tool_names-only reference must NOT look like an orphan,
        #              and must count for reclaim.
        sessions = [
            {"id": "a", "age_days": 200, "tn": "p1"},
            {"id": "b", "age_days": 200, "tn": "p1"},
        ]
        prompts = [{"hash": "p1", "text": "Z" * 500}]
        root = build_fixture(tmp / "L3", sessions=sessions, prompts=prompts)
        rep = run_audit(root)
        c5 = finding(rep, "C5")
        check("L3 tool_names-only prompt is not a phantom orphan",
              c5 is not None and c5["status"] == "OK" and c5["evidence"].get("orphans") == 0,
              "orphans=%s" % (c5 or {}).get("evidence", {}).get("orphans"))
        check("L3 tool_names-only prompt still counts toward reclaim",
              rep["summary"]["reclaimable_now_prompts"] == 1,
              "got %d" % rep["summary"]["reclaimable_now_prompts"])

        # Fixture L4: a genuinely orphaned prompt must be DETECTED.
        sessions = [{"id": "a", "age_days": 1, "sph": "p1"}]
        prompts = [{"hash": "p1", "text": "A" * 100},
                   {"hash": "pX", "text": "B" * 700}]
        root = build_fixture(tmp / "L4", sessions=sessions, prompts=prompts)
        rep = run_audit(root)
        c5 = finding(rep, "C5")
        check("L4 real orphan prompt IS detected",
              c5 is not None and c5["evidence"].get("orphans") == 1,
              "orphans=%s" % (c5 or {}).get("evidence", {}).get("orphans"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# 2. CHAIN -- the real installation must reach the data
# --------------------------------------------------------------------------

def test_chain_on_real_box():
    home = Path.home() / ".hermes"
    db = home / "state.db"
    if not db.exists():
        check("chain: real state.db present", False, "no ~/.hermes/state.db")
        return
    rep = run_audit(home)
    # Known true positives on this machine, established by direct inspection:
    #   sessions.auto_prune=false and checkpoints.auto_prune=false
    #   system_prompts holds ~180 MB
    c1 = finding(rep, "C1")
    c2 = finding(rep, "C2")
    c3 = finding(rep, "C3")
    check("chain: C1 detects the known-true sessions.auto_prune=false",
          c1 is not None and c1["status"] == "GAP",
          "status=%s" % (c1 or {}).get("status"))
    check("chain: C2 detects the known-true checkpoints.auto_prune=false",
          c2 is not None and c2["status"] == "GAP",
          "status=%s" % (c2 or {}).get("status"))
    check("chain: C3 reads the real prompt payload (>150 MB)",
          c3 is not None and c3["evidence"].get("prompt_bytes", 0) > 150e6,
          "bytes=%s" % (c3 or {}).get("evidence", {}).get("prompt_bytes"))
    check("chain: reclaim number is positive and plausible (100-200 MB)",
          100e6 < rep["summary"]["reclaimable_now_bytes"] < 200e6,
          "bytes=%s" % rep["summary"]["reclaimable_now_bytes"])


# --------------------------------------------------------------------------
# 3. MUTATION -- flipping the data flips the result
# --------------------------------------------------------------------------

def test_mutation():
    tmp = Path(tempfile.mkdtemp(prefix="rea-mut-"))
    try:
        sessions = [{"id": "s%d" % i, "age_days": 200, "sph": "p1"} for i in range(4)]
        prompts = [{"hash": "p1", "text": "A" * 1000}]

        # baseline: auto_prune OFF -> C1 is a GAP
        base = build_fixture(tmp / "base", sessions=sessions, prompts=prompts,
                             auto_prune=False)
        rep_base = run_audit(base)
        check("mutation baseline: C1 GAP when auto_prune is false",
              finding(rep_base, "C1")["status"] == "GAP")

        # mutate: auto_prune ON -> C1 must flip to OK
        mut = build_fixture(tmp / "mut", sessions=sessions, prompts=prompts,
                            auto_prune=True)
        rep_mut = run_audit(mut)
        check("mutation: C1 flips to OK when auto_prune is true",
              finding(rep_mut, "C1")["status"] == "OK",
              "status=%s" % finding(rep_mut, "C1")["status"])

        # restore -> flips back to GAP (proves the result tracks the data)
        back = build_fixture(tmp / "back", sessions=sessions, prompts=prompts,
                             auto_prune=False)
        rep_back = run_audit(back)
        check("mutation restored: C1 flips back to GAP",
              finding(rep_back, "C1")["status"] == "GAP")

        # mutate the AGE: make every session new -> reclaim must drop to 0
        young = [{"id": "s%d" % i, "age_days": 1, "sph": "p1"} for i in range(4)]
        mut2 = build_fixture(tmp / "mut2", sessions=young, prompts=prompts)
        rep_mut2 = run_audit(mut2)
        check("mutation: reclaim drops to 0 when sessions are new",
              rep_mut2["summary"]["reclaimable_now_bytes"] == 0,
              "bytes=%s" % rep_mut2["summary"]["reclaimable_now_bytes"])

        # mutate the SHARING: add one new session on p1 -> reclaim must drop
        mixed = list(sessions) + [{"id": "fresh", "age_days": 1, "sph": "p1"}]
        mut3 = build_fixture(tmp / "mut3", sessions=mixed, prompts=prompts)
        rep_mut3 = run_audit(mut3)
        check("mutation: adding one new referrer drops reclaim to 0",
              rep_mut3["summary"]["reclaimable_now_bytes"] == 0,
              "bytes=%s" % rep_mut3["summary"]["reclaimable_now_bytes"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# 4. INVARIANTS -- not tied to any one known bug
# --------------------------------------------------------------------------

def test_invariants():
    # INV-1: reference-counted reclaim must never exceed the naive share
    tmp = Path(tempfile.mkdtemp(prefix="rea-inv-"))
    try:
        sessions = [{"id": "old%d" % i, "age_days": 200, "sph": "p1"} for i in range(9)]
        sessions.append({"id": "new", "age_days": 1, "sph": "p1"})
        prompts = [{"hash": "p1", "text": "A" * 1000}]
        root = build_fixture(tmp / "I1", sessions=sessions, prompts=prompts)
        rep = run_audit(root)
        c4 = finding(rep, "C4")
        naive = c4["evidence"]["naive_share"]
        true = c4["evidence"]["true_share"]
        check("INV-1 reference-counted reclaim <= naive row-count share",
              true <= naive + 1e-9,
              "naive=%.4f true=%.4f" % (naive, true))

        # INV-3: empty store must not crash and must report zero
        empty = tmp / "empty"
        empty.mkdir()
        (empty / "config.yaml").write_text("sessions:\n  auto_prune: true\n",
                                           encoding="utf-8")
        try:
            rep_e = run_audit(empty)
            ok = (rep_e["summary"]["reclaimable_now_bytes"] == 0
                  and rep_e["summary"]["reclaimable_now_prompts"] == 0)
            check("INV-3 empty store reports zero and does not crash", ok)
        except Exception as exc:
            check("INV-3 empty store reports zero and does not crash", False, str(exc))

        # INV-4: every finding has a non-empty detail
        allok = all(f.get("detail") for f in rep["findings"])
        check("INV-4 every finding carries a non-empty detail", allok)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("=" * 70)
    print("RETENTION ECONOMICS AUDIT -- NEGATIVE CONTROL")
    print("=" * 70)
    test_logic()
    print()
    test_chain_on_real_box()
    print()
    test_mutation()
    print()
    test_invariants()
    print()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("=" * 70)
    print("RESULT: %d/%d PASS" % (passed, total))
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print("  FAILED: %s  %s" % (name, detail))
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
