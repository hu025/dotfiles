#!/usr/bin/env python3
"""Negative-control suite for cron_resource_audit.py.

An auditor that reports "0 problems" on a machine that demonstrably has them
is worse than no auditor. These tests pin the auditor to ground truth:

  * a synthetic roster WITH a known collision must be detected
  * a synthetic roster WITHOUT collisions must report none (no false positives)
  * alias mapping must fire (the writer-script -> daily-log indirection)
  * the naive-RMW scan must not flag a file that already locks
  * an empty/garbage jobs file must not crash

Run: python3 test_cron_resource_audit.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cron_resource_audit as A  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append((name, detail))
        print(f"  FAIL  {name} :: {detail}")


def write_jobs(jobs):
    fd, path = tempfile.mkstemp(suffix=".json", dir="/home/saber/.hermes/cache/scratch")
    with open(fd, "w", encoding="utf-8") as handle:
        json.dump({"jobs": jobs}, handle)
    return Path(path)


def job(name, prompt, no_agent=False, jid=None):
    return {"id": jid or name, "name": name, "prompt": prompt,
            "no_agent": no_agent, "schedule": {"expr": "* * * * *"}}


def test_detects_known_collision():
    print("\n[1] detects a known collision")
    jobs = [
        job("alpha", f"run python3 {A.HOME}/.hermes/self-improvement/agent_core.py learning x y z"),
        job("beta", f"also {A.HOME}/.hermes/self-improvement/agent_core.py improve a b c"),
    ]
    path = write_jobs(jobs)
    try:
        shared = A.collect_shared(A.agent_jobs(A.load_jobs(path)))
        hit = [k for k in shared if "learning_<date>" in k]
        check("alias indirection is detected (agent_core.py -> learning log)",
              bool(hit), str(shared))
        check("both jobs are named as contenders",
              bool(hit) and set(shared[hit[0]]) == {"alpha", "beta"}, str(shared))
    finally:
        path.unlink()


def test_no_false_positive():
    print("\n[2] no false positive on disjoint jobs")
    jobs = [
        job("alpha", f"write {A.HOME}/.hermes/self-improvement/research_queue.json"),
        job("beta", f"read {A.HOME}/.hermes/memories/MEMORY.md"),
    ]
    path = write_jobs(jobs)
    try:
        shared = A.collect_shared(A.agent_jobs(A.load_jobs(path)))
        check("disjoint jobs report no shared resource", shared == {}, str(shared))
    finally:
        path.unlink()


def test_no_agent_excluded():
    print("\n[3] no_agent jobs are excluded")
    jobs = [
        job("script", f"{A.HOME}/.hermes/self-improvement/research_queue.json", no_agent=True),
        job("agent1", f"{A.HOME}/.hermes/self-improvement/research_queue.json"),
    ]
    path = write_jobs(jobs)
    try:
        agents = A.agent_jobs(A.load_jobs(path))
        shared = A.collect_shared(agents)
        check("no_agent job is not counted as an agent contender",
              all("script" not in v for v in shared.values()), str(shared))
    finally:
        path.unlink()


def test_per_run_files_excluded():
    print("\n[4] per-run date-stamped outputs are not shared resources")
    jobs = [
        job("alpha", f"write {A.HOME}/.hermes/self-improvement/reports/daily/daily_YYYY-MM-DD.md"),
        job("beta", f"write {A.HOME}/.hermes/self-improvement/reports/weekly/weekly_YYYY-MM-DD.md"),
    ]
    path = write_jobs(jobs)
    try:
        shared = A.collect_shared(A.agent_jobs(A.load_jobs(path)))
        check("date-stamped report paths are excluded", shared == {}, str(shared))
    finally:
        path.unlink()


def test_locked_file_not_flagged():
    print("\n[5] naive-RMW scan respects existing locks")
    tmp = Path(tempfile.mkdtemp(dir="/home/saber/.hermes/cache/scratch"))
    safe = tmp / "safe.py"
    safe.write_text("import fcntl\ndef f():\n    data = read_json()\n    write_text(data)\n")
    unsafe = tmp / "unsafe.py"
    unsafe.write_text("def f():\n    data = read_text()\n    write_text(data)\n")
    try:
        findings = A.scan_naive_rmw([tmp])
        check("file using fcntl is NOT flagged", str(safe) not in findings, str(findings))
        check("file with no lock IS flagged", str(unsafe) in findings, str(findings))
    finally:
        for f in tmp.glob("*"):
            f.unlink()
        tmp.rmdir()


def test_empty_and_garbage_jobs():
    print("\n[6] degenerate job stores do not crash")
    for payload, label in ((b"{}", "empty dict"), (b"[]", "empty list"),
                            (b"not json at all", "garbage")):
        fd, path = tempfile.mkstemp(suffix=".json", dir="/home/saber/.hermes/cache/scratch")
        with open(fd, "wb") as handle:
            handle.write(payload)
        try:
            jobs = A.load_jobs(Path(path))
            shared = A.collect_shared(A.agent_jobs(jobs))
            check(f"{label} handled without crashing", isinstance(shared, dict), str(shared))
        except Exception as exc:
            check(f"{label} handled without crashing", False, repr(exc))
        finally:
            Path(path).unlink()


def test_real_machine_shows_the_gap():
    print("\n[7] real machine still reports the known gap")
    jobs = A.load_jobs(Path(A.DEFAULT_JOBS))
    agents = A.agent_jobs(jobs)
    shared = A.collect_shared(agents)
    check("real machine has agent jobs", len(agents) >= 8, str(len(agents)))
    check("real machine has shared resources", len(shared) >= 5, str(len(shared)))
    logs = [k for k in shared if "logs/learning" in k]
    check("the daily learning log is a known shared resource", bool(logs), str(list(shared)))
    check("at least 4 jobs contend for it", bool(logs) and len(shared[logs[0]]) >= 4,
          str(shared.get(logs[0]) if logs else None))


def main():
    print("=" * 68)
    print("cron_resource_audit.py negative-control suite")
    print("=" * 68)
    for fn in (test_detects_known_collision, test_no_false_positive,
               test_no_agent_excluded, test_per_run_files_excluded,
               test_locked_file_not_flagged, test_empty_and_garbage_jobs,
               test_real_machine_shows_the_gap):
        try:
            fn()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAIL.append((fn.__name__, f"EXCEPTION {exc!r}"))
    print()
    print("=" * 68)
    print(f"PASS {len(PASS)}   FAIL {len(FAIL)}")
    if FAIL:
        for name, detail in FAIL:
            print(f"  FAILED: {name} :: {detail}")
        return 1
    print("all negative controls passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
