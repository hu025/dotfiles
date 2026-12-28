#!/usr/bin/env python3
"""Prove the fenced lease cures the measured write-loss race.

The defect was measured on this machine: 32 concurrent `agent_core learning`
calls landed only 3 records (91% loss) and 2 writers crashed with
JSONDecodeError. This script reproduces that race twice:

  BASELINE  -- naive read-modify-write (what agent_core.py does today)
  FIXED     -- same workload, but each writer holds a fenced lease and the
                write goes through an atomic replace

Then it asserts the fixed path loses nothing and produces no torn file.

Run: python3 verify_fencing_cures_race.py [--concurrency 32]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resource_lease as rl  # noqa: E402

SCRATCH = Path("/home/saber/.hermes/cache/scratch")


def naive_rmw(target: Path, tag: str):
    """Exactly agent_core.write_json's pattern: read -> mutate -> write_text."""
    data = json.loads(target.read_text(encoding="utf-8", errors="replace"), strict=False)
    data.append({"tag": tag})
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def fenced_rmw(target: Path, tag: str, db: str, resource: str):
    """Hold a fenced lease, then write.

    Policy: WAIT, do not refuse. An append-only log must not lose a record
    just because another writer held the lease. Refusing protects the file
    but drops the work -- that is a fail-closed design, and for additive
    work it is the wrong trade.
    """
    conn = rl.connect(db)
    holder = f"pid={os.getpid()}:{tag}"
    fence, busy = rl.acquire(conn, resource, holder, 120, wait=60.0)
    if fence is None:
        conn.close()
        return "busy"
    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="replace"), strict=False)
        data.append({"tag": tag})
        ok, why = rl.fenced_write(conn, resource, fence, holder, target,
                                   json.dumps(data, ensure_ascii=False, indent=2))
        return "ok" if ok else f"rejected:{why}"
    finally:
        rl.release(conn, resource, holder)
        conn.close()


def run(workload, target: Path, n: int, db=None, resource=None):
    if target.exists():
        target.unlink()
    target.write_text("[]")
    errors, results = [], []
    lock = threading.Lock()

    def worker(i):
        tag = f"w{i}"
        try:
            if workload == "naive":
                naive_rmw(target, tag)
                res = "ok"
            else:
                res = fenced_rmw(target, tag, db, resource)
        except Exception as exc:
            res = "error"
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")
        with lock:
            results.append(res)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - start

    landed, corrupt = 0, None
    try:
        landed = len(json.loads(target.read_text(encoding="utf-8", errors="replace")))
    except Exception as exc:
        corrupt = f"{type(exc).__name__}: {exc}"
    return {"submitted": n, "landed": landed, "lost": n - landed,
            "errors": errors, "corrupt": corrupt, "results": results,
            "elapsed": round(elapsed, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=32)
    args = ap.parse_args()
    n = args.concurrency

    print("=" * 68)
    print(f"Fenced-lease race verification (concurrency={n})")
    print("=" * 68)

    target = SCRATCH / "race_verify.json"
    db = str(SCRATCH / "race_verify_leases.db")
    for suffix in ("", "-wal", "-shm"):
        p = Path(db + suffix)
        if p.exists():
            p.unlink()

    base = run("naive", target, n)
    print("\n-- BASELINE: naive read-modify-write (today's agent_core pattern) --")
    print(f"  submitted   {base['submitted']}")
    print(f"  landed      {base['landed']}")
    print(f"  LOST        {base['lost']}  ({100*base['lost']/base['submitted']:.1f}%)")
    print(f"  crashed     {len(base['errors'])} writer(s)")
    for e in base["errors"][:3]:
        print(f"               {e[:110]}")
    print(f"  file torn   {'YES -> ' + base['corrupt'] if base['corrupt'] else 'no'}")

    fixed = run("fenced", target, n, db=db, resource="race-verify")
    print("\n-- FIXED: fenced lease + atomic replace --")
    print(f"  submitted   {fixed['submitted']}")
    print(f"  landed      {fixed['landed']}")
    print(f"  LOST        {fixed['lost']}")
    print(f"  crashed     {len(fixed['errors'])} writer(s)")
    print(f"  file torn   {'YES -> ' + fixed['corrupt'] if fixed['corrupt'] else 'no'}")
    busy = sum(1 for r in fixed["results"] if r == "busy")
    rejected = sum(1 for r in fixed["results"] if str(r).startswith("rejected"))
    print(f"  refused     {busy} (busy) + {rejected} (fenced out) -- "
          f"loudly, not silently")

    print()
    print("=" * 68)
    failures = []
    if fixed["lost"] != 0:
        failures.append(f"fixed path still lost {fixed['lost']} record(s)")
    if fixed["corrupt"]:
        failures.append(f"fixed path produced a torn file: {fixed['corrupt']}")
    if fixed["errors"]:
        failures.append(f"fixed path had {len(fixed['errors'])} crash(es)")
    if base["lost"] == 0:
        print("NOTE: the baseline did not lose records this run "
              "(timing-dependent); the fix is still required for correctness.")
    if failures:
        for f in failures:
            print(f"  FAILED: {f}")
        return 1
    print(f"VERIFIED: fenced lease + atomic replace loses 0/{n} records "
          f"(baseline lost {base['lost']}/{base['submitted']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
