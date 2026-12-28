#!/usr/bin/env python3
"""Negative-control suite for resource_lease.py.

A fencing implementation that is never attacked is an untested implementation.
Every assertion below deliberately constructs the failure mode it claims to
prevent and asserts the tool REJECTS it.

Run: python3 test_resource_lease.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEASE = HERE / "resource_lease.py"

sys.path.insert(0, str(HERE))
import resource_lease as rl  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append((name, detail))
        print(f"  FAIL  {name} :: {detail}")


def tmpdb():
    fd, path = tempfile.mkstemp(suffix=".db", dir="/home/saber/.hermes/cache/scratch")
    os.close(fd)
    os.unlink(path)
    return path


# ── 1. lease exclusivity ──────────────────────────────────────────────────
def test_exclusivity():
    print("\n[1] lease exclusivity")
    db = tmpdb()
    conn = rl.connect(db)
    f1, busy1 = rl.acquire(conn, "res-a", "pid=1:h1", 60)
    check("first acquire succeeds", f1 == 1 and busy1 is None, f"fence={f1} busy={busy1}")
    f2, busy2 = rl.acquire(conn, "res-a", "pid=2:h2", 60)
    check("second acquire on same resource is refused", f2 is None and busy2["busy"],
          f"fence={f2} busy={busy2}")
    check("refusal reports the current holder", busy2.get("holder") == "pid=1:h1",
          str(busy2))
    rl.release(conn, "res-a", "pid=1:h1")
    f3, _ = rl.acquire(conn, "res-a", "pid=3:h3", 60)
    check("after release the resource is acquirable again", f3 is not None, str(f3))
    check("fence strictly increases across handovers", f3 == 2, f"fence={f3}")
    conn.close()


# ── 2. fencing: the stale holder is refused ───────────────────────────────
def test_fencing():
    print("\n[2] fencing token rejects the stale holder")
    db = tmpdb()
    conn = rl.connect(db)
    f1, _ = rl.acquire(conn, "res-b", "pid=1:old", 60)
    check("holder A acquires with fence 1", f1 == 1, str(f1))
    # simulate A being paused past its TTL, then B taking over
    conn.execute("UPDATE resource_leases SET expires_at=? WHERE resource=?",
                 (time.time() - 1, "res-b"))
    f2, _ = rl.acquire(conn, "res-b", "pid=2:new", 60)
    check("B takes over with a higher fence", f2 == 2, str(f2))
    # A wakes up believing it still owns the resource
    ok, why = rl.check_fence(conn, "res-b", f1, "pid=1:old")
    check("stale fence 1 is REFUSED after handover", not ok, why)
    check("refusal explains the fence gap", "stale fence" in why, why)
    ok2, why2 = rl.check_fence(conn, "res-b", f2, "pid=2:new")
    check("current fence 2 is accepted", ok2, why2)
    conn.close()


# ── 3. the resource enforces, not the client ──────────────────────────────
def test_fenced_write_rejects_stale():
    print("\n[3] fenced write refuses a stale writer")
    db = tmpdb()
    conn = rl.connect(db)
    target = Path(tempfile.mkdtemp(dir="/home/saber/.hermes/cache/scratch")) / "artifact.json"
    f1, _ = rl.acquire(conn, "res-c", "pid=1:old", 60)
    rl.fenced_write(conn, "res-c", f1, "pid=1:old", target, json.dumps({"v": 1}))
    conn.execute("UPDATE resource_leases SET expires_at=? WHERE resource=?",
                 (time.time() - 1, "res-c"))
    f2, _ = rl.acquire(conn, "res-c", "pid=2:new", 60)
    rl.fenced_write(conn, "res-c", f2, "pid=2:new", target, json.dumps({"v": 2}))
    ok, why = rl.fenced_write(conn, "res-c", f1, "pid=1:old", target, json.dumps({"v": 99}))
    check("stale writer's write is rejected", not ok, why)
    data = json.loads(target.read_text())
    check("artifact still holds the NEWER value", data["v"] == 2, str(data))
    conn.close()


# ── 4. atomic write: reader never sees a torn file ───────────────────────
def test_atomic_write():
    print("\n[4] atomic replace -- no torn file")
    db = tmpdb()
    conn = rl.connect(db)
    target = Path(tempfile.mkdtemp(dir="/home/saber/.hermes/cache/scratch")) / "big.json"
    fence, _ = rl.acquire(conn, "res-d", "pid=1:w", 60)
    payload = json.dumps({"blob": "x" * 200000})
    rl.fenced_write(conn, "res-d", fence, "pid=1:w", target, payload)
    stop = threading.Event()
    bad = []

    def reader():
        while not stop.is_set():
            try:
                text = target.read_text(encoding="utf-8")
                json.loads(text)
            except FileNotFoundError:
                pass
            except Exception as exc:
                bad.append(repr(exc))

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for i in range(12):
        rl.fenced_write(conn, "res-d", fence, "pid=1:w", target, json.dumps({"blob": "y" * 200000}))
    stop.set()
    for t in threads:
        t.join()
    check("no reader ever saw a torn/partial JSON file", not bad, str(bad[:3]))
    leftovers = list(target.parent.glob(".fence-*"))
    check("no temp files left behind", not leftovers, str(leftovers))
    conn.close()


# ── 5. the loser of a race loses loudly, not silently ────────────────────
def test_concurrent_acquire_exactly_one_winner():
    print("\n[5] concurrent acquire -> exactly one winner")
    db = tmpdb()
    conn = rl.connect(db)
    results = []
    lock = threading.Lock()

    def worker(i):
        c = rl.connect(db)
        f, busy = rl.acquire(c, "res-e", f"pid={os.getpid()}:w{i}", 60)
        with lock:
            results.append((f, busy))
        c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [r for r in results if r[0] is not None]
    losers = [r for r in results if r[0] is None]
    check("exactly one winner among 12 contenders", len(winners) == 1,
          f"winners={len(winners)}")
    check("all 11 losers were told why", all(r[1] and r[1].get("busy") for r in losers),
          str(losers[:2]))
    check("winner's fence is 1", winners and winners[0][0] == 1, str(winners))
    conn.close()


# ── 6. crash safety: a dead holder must not block the resource ───────────
def test_dead_holder_releases():
    print("\n[6] crashed holder does not block forever")
    db = tmpdb()
    conn = rl.connect(db)
    # a holder whose pid cannot exist
    rl.acquire(conn, "res-f", "pid=999999999:ghost", 3600)
    f, busy = rl.acquire(conn, "res-f", "pid=1:live", 60)
    check("resource is reclaimable when the holder's pid is gone", f is not None,
          f"fence={f} busy={busy}")
    conn.close()


# ── 7. fence counter never goes backwards across expiry ───────────────────
def test_fence_monotonic_across_expiry():
    print("\n[7] fence never reused after expiry")
    db = tmpdb()
    conn = rl.connect(db)
    seen = []
    for i in range(5):
        conn.execute("UPDATE resource_leases SET expires_at=? WHERE resource=?",
                     (time.time() - 1, "res-g"))
        f, _ = rl.acquire(conn, "res-g", f"pid={i}:h", 60)
        seen.append(f)
    check("fences are strictly increasing", all(b > a for a, b in zip(seen, seen[1:])),
          str(seen))
    check("no fence was ever reused", len(set(seen)) == len(seen), str(seen))
    conn.close()


# ── 8. unknown / forged fence is refused ─────────────────────────────────
def test_forged_fence():
    print("\n[8] forged / unknown fence refused")
    db = tmpdb()
    conn = rl.connect(db)
    f, _ = rl.acquire(conn, "res-h", "pid=1:real", 60)
    ok, why = rl.check_fence(conn, "res-h", 9999, "pid=1:real")
    check("a fence above the counter is refused", not ok, why)
    ok2, why2 = rl.check_fence(conn, "res-h", f, "pid=999:impostor")
    check("wrong holder is refused", not ok2, why2)
    ok3, why3 = rl.check_fence(conn, "res-h", "not-a-number", "pid=1:real")
    check("non-numeric fence is refused, not crashed on", not ok3, why3)
    conn.close()


# ── 9. fenced read: a holder that lost the lease must not read ───────────
def test_fenced_read():
    print("\n[9] fenced read")
    db = tmpdb()
    conn = rl.connect(db)
    target = Path(tempfile.mkdtemp(dir="/home/saber/.hermes/cache/scratch")) / "r.json"
    target.write_text('{"gen": 1}')
    f1, _ = rl.acquire(conn, "res-i", "pid=1:old", 60)
    ok, why, data = rl.fenced_read(conn, "res-i", f1, "pid=1:old", target)
    check("current holder may read", ok and data == '{"gen": 1}', f"{ok} {why}")
    conn.execute("UPDATE resource_leases SET expires_at=? WHERE resource=?",
                 (time.time() - 1, "res-i"))
    f2, _ = rl.acquire(conn, "res-i", "pid=2:new", 60)
    ok2, why2, _ = rl.fenced_read(conn, "res-i", f1, "pid=1:old", target)
    check("stale holder is refused the read", not ok2, why2)
    conn.close()


# ── 10. CLI contract ──────────────────────────────────────────────────────
def test_cli():
    print("\n[10] CLI exit codes")
    db = tmpdb()
    env = dict(os.environ, HERMES_RESOURCE_LEASE_DB=db)

    def run(*args):
        return subprocess.run([sys.executable, str(LEASE), *args],
                              capture_output=True, text=True, env=env, timeout=60)

    r = run("acquire", "cli-res", "--ttl", "60", "--holder", "pid=1:cli")
    check("acquire exits 0", r.returncode == 0, r.stderr[-200:])
    payload = json.loads(r.stdout)
    check("acquire prints the fence", payload.get("fence") == 1, r.stdout[:200])
    r2 = run("acquire", "cli-res", "--ttl", "60", "--holder", "pid=2:cli")
    check("second acquire exits 3 (busy)", r2.returncode == rl.EXIT_BUSY, str(r2.returncode))
    r3 = run("status", "cli-res")
    st = json.loads(r3.stdout)
    check("status reports holder and max fence", st["holder"] == "pid=1:cli" and st["max_fence"] == 1,
          r3.stdout[:300])
    r4 = run("release", "cli-res", "--holder", "pid=2:cli")
    check("release by a non-owner exits 4 (rejected)", r4.returncode == rl.EXIT_REJECTED,
          str(r4.returncode))
    r5 = run("release", "cli-res", "--holder", "pid=1:cli")
    check("release by the owner exits 0", r5.returncode == 0, str(r5.returncode))
    r6 = run("fenced-write", "cli-res", "--fence", "1", "--holder", "pid=1:cli",
             "--target", "/tmp/x.json", "--content", "{}")
    check("fenced write after release is rejected (exit 4)", r6.returncode == rl.EXIT_REJECTED,
          str(r6.returncode) + " " + r6.stdout[:200])


# ── 11. empty / degenerate inputs must not crash ─────────────────────────
def test_edge_cases():
    print("\n[11] degenerate inputs")
    db = tmpdb()
    conn = rl.connect(db)
    f, _ = rl.acquire(conn, "", "pid=1:x", 60)
    check("empty resource name does not crash", f is not None, str(f))
    f2, _ = rl.acquire(conn, "res-j", "pid=1:x", 0.0)
    check("zero ttl is clamped, not rejected", f2 is not None, str(f2))
    ok, why = rl.check_fence(conn, "never-acquired", 1, "pid=1:x")
    check("fence check on an unknown resource is refused, not crashed", not ok, why)
    conn.close()


def main():
    print("=" * 68)
    print("resource_lease.py negative-control suite")
    print("=" * 68)
    for fn in (test_exclusivity, test_fencing, test_fenced_write_rejects_stale,
               test_atomic_write, test_concurrent_acquire_exactly_one_winner,
               test_dead_holder_releases, test_fence_monotonic_across_expiry,
               test_forged_fence, test_fenced_read, test_cli, test_edge_cases):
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
