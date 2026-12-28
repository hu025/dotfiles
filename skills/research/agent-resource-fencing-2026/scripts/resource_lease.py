#!/usr/bin/env python3
"""Resource-scoped, fenced lease for local agent/cron concurrency control.

WHY THIS EXISTS
---------------
A per-job "already running" guard stops a job from overlapping *itself*. It
does nothing to stop two *different* jobs from touching the same shared
resource at the same time (research_queue.json, agent_core.py's daily logs,
the dotfiles repo). Measured on this machine: 32 concurrent `agent_core
learning` calls landed only 3 records (91% loss) and 2 writers crashed on
JSONDecodeError.

A plain lease is only a polite suggestion: a holder that pauses past its TTL
wakes up believing it still owns the resource and writes stale data. A
*fencing token* fixes that by moving the safety check to the resource itself:

  - every acquisition gets a strictly increasing token
  - the token is never reused and never goes backwards (even across expiry)
  - every write carries the token
  - the resource rejects any write whose token is not the current maximum

Design rules taken from the literature (Kleppmann; Chubby; etcd):
  * The token must be issued *before* the holder reads the resource
    (otherwise a paused reader can mix old and new content).
  * The comparison and the write must be one atomic step. SELECT-then-UPDATE
    lets a lower token win; a single conditional UPDATE lets it win 0 times.
  * A token is only useful if the *resource* enforces it. A lease alone
    protects the right to start, not the correctness of the write.

STORAGE
-------
SQLite (WAL) at ~/.hermes/state/resource_leases.db
  resource_leases(resource PK, holder, fence, acquired_at, expires_at)
  resource_fences(resource PK, fence)      -- monotonic counter, never reused
  protected_resources(resource PK, note)    -- registry the audit script reads
  artifact_writes(id, resource, target, fence, written_at)

EXIT CODES
----------
  0 ok / accepted      2 usage error      3 busy (lease held by someone else)
  4 rejected by fencing (stale token / lost ownership)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_DB = Path(
    os.environ.get(
        "HERMES_RESOURCE_LEASE_DB",
        Path.home() / ".hermes" / "state" / "resource_leases.db",
    )
)

EXIT_BUSY = 3
EXIT_REJECTED = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS resource_leases(
  resource    TEXT PRIMARY KEY,
  holder      TEXT NOT NULL,
  fence       INTEGER NOT NULL,
  acquired_at REAL NOT NULL,
  expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS resource_fences(
  resource TEXT PRIMARY KEY,
  fence    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS protected_resources(
  resource   TEXT PRIMARY KEY,
  note       TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS artifact_writes(
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  resource   TEXT NOT NULL,
  target     TEXT,
  fence      INTEGER,
  written_at REAL
);
"""


# ── plumbing ──────────────────────────────────────────────────────────────
def connect(db_path=None) -> sqlite3.Connection:
    path = Path(db_path or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def default_holder() -> str:
    return f"pid={os.getpid()}:host={socket.gethostname()}:t={int(time.time())}"


def holder_is_dead(holder: str) -> bool:
    """True when the holder's pid is gone (crashed holder must not block forever)."""
    if not holder:
        return False
    m = re.search(r"pid=(\d+)", holder)
    if not m:
        return False
    pid = int(m.group(1))
    if pid == os.getpid():
        return False
    return not Path(f"/proc/{pid}").exists()


def _now() -> float:
    return time.time()


# ── core operations ───────────────────────────────────────────────────────
def acquire(conn, resource: str, holder: str, ttl: float, wait: float = 0.0,
            poll: float = 0.05):
    """Return (fence, None) on success or (None, info) when busy.

    The fence counter is bumped and persisted *before* this returns, so the
    holder's token is already the current maximum by the time it reads
    anything. That ordering is what stops a paused old holder from writing.

    `wait` seconds turns "refuse" into "wait for the current holder to
    finish". This matters: for an append-only log, refusing the writer
    protects the file but LOSES the record. Two different jobs need different
    policies:

      * wait > 0  -- additive work that must not be dropped (log appends).
      * wait == 0 -- exclusive work where running twice is the harm
                     (a git push, a book upload). Refusing is correct.
    """
    deadline = _now() + max(0.0, float(wait))
    while True:
        now = _now()
        expires_at = now + max(0.1, float(ttl))
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT holder, fence, expires_at FROM resource_leases WHERE resource=?",
                (resource,),
            ).fetchone()
            if row and float(row[2]) > now and not holder_is_dead(row[0]):
                conn.execute("COMMIT")
                if now >= deadline:
                    return None, {"busy": True, "holder": row[0], "fence": row[1],
                                  "expires_at": row[2]}
                time.sleep(poll)
                continue
            cur = conn.execute(
                "SELECT fence FROM resource_fences WHERE resource=?", (resource,)
            ).fetchone()
            new_fence = int(cur[0]) + 1 if cur else 1
            conn.execute(
                "INSERT INTO resource_fences(resource, fence) VALUES(?,?) "
                "ON CONFLICT(resource) DO UPDATE SET fence=MAX(resource_fences.fence, excluded.fence)",
                (resource, new_fence),
            )
            conn.execute(
                "INSERT INTO resource_leases(resource, holder, fence, acquired_at, expires_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(resource) DO UPDATE SET "
                "holder=excluded.holder, fence=excluded.fence, "
                "acquired_at=excluded.acquired_at, expires_at=excluded.expires_at",
                (resource, holder, new_fence, now, expires_at),
            )
            conn.execute("COMMIT")
            return new_fence, None
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise


def renew(conn, resource: str, holder: str, ttl: float):
    now = _now()
    expires_at = now + max(0.1, float(ttl))
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "UPDATE resource_leases SET expires_at=? WHERE resource=? AND holder=?",
            (expires_at, resource, holder),
        )
        ok = cur.rowcount > 0
        conn.execute("COMMIT")
        return ok, expires_at
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def release(conn, resource: str, holder: str) -> bool:
    """Release only if we still own it (conditional delete)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "DELETE FROM resource_leases WHERE resource=? AND holder=?",
            (resource, holder),
        )
        ok = cur.rowcount > 0
        conn.execute("COMMIT")
        return ok
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def check_fence(conn, resource: str, fence: int, holder: str):
    """The fencing check. Lives at the resource, not in the client."""
    row = conn.execute(
        "SELECT holder, fence, expires_at FROM resource_leases WHERE resource=?",
        (resource,),
    ).fetchone()
    if row is None:
        return False, "no lease held for this resource"
    cur = conn.execute(
        "SELECT fence FROM resource_fences WHERE resource=?", (resource,)
    ).fetchone()
    if cur is None:
        return False, "no fence counter for this resource"
    max_fence = int(cur[0])
    try:
        fence = int(fence)
    except (TypeError, ValueError):
        return False, f"non-numeric fence {fence!r}"
    if fence < max_fence:
        return False, f"stale fence {fence} < current {max_fence}"
    if fence > max_fence:
        return False, f"unknown fence {fence} > current {max_fence}"
    if int(row[1]) != fence:
        return False, f"lease fence {row[1]} != presented fence {fence}"
    if row[0] != holder:
        return False, f"holder mismatch: lease held by {row[0]!r}"
    if float(row[2]) < _now():
        return False, f"lease expired at {row[2]}"
    return True, "ok"


def atomic_write(path, content: str):
    """Write via temp file + os.replace so a reader never sees a partial file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".fence-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fenced_write(conn, resource: str, fence: int, holder: str, target, content: str):
    """Write `content` to `target` only if the presented fence is current.

    The fence check and the lease-ownership check happen inside one write
    transaction, so a concurrent fenced writer cannot interleave between them.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        ok, why = check_fence(conn, resource, fence, holder)
        if not ok:
            conn.execute("ROLLBACK")
            return False, why
        atomic_write(target, content)
        conn.execute(
            "INSERT INTO artifact_writes(resource, target, fence, written_at) VALUES(?,?,?,?)",
            (resource, str(target), int(fence), _now()),
        )
        conn.execute("COMMIT")
        return True, "ok"
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def fenced_read(conn, resource: str, fence: int, holder: str, target=None):
    """Read only if the presented fence is still current.

    This is the "show your token before you read" half of the protocol. A
    holder that lost the lease must not read the resource either, because the
    content it would read may be a mix of two generations.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        ok, why = check_fence(conn, resource, fence, holder)
        if not ok:
            conn.execute("ROLLBACK")
            return False, why, None
        data = None
        if target:
            p = Path(target)
            if p.exists():
                data = p.read_text(encoding="utf-8", errors="replace")
        conn.execute("COMMIT")
        return True, "ok", data
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


# ── CLI ───────────────────────────────────────────────────────────────────
def _cmd_acquire(args):
    conn = connect(args.db)
    holder = args.holder or default_holder()
    fence, busy = acquire(conn, args.resource, holder, args.ttl, wait=args.wait)
    if fence is None:
        payload = {"acquired": False, "resource": args.resource, **busy}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_BUSY
    payload = {"acquired": True, "resource": args.resource, "fence": fence,
               "holder": holder, "ttl": args.ttl,
               "expires_at": _now() + args.ttl}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_renew(args):
    conn = connect(args.db)
    ok, expires = renew(conn, args.resource, args.holder, args.ttl)
    print(json.dumps({"renewed": ok, "resource": args.resource,
                      "expires_at": expires}, ensure_ascii=False, indent=2))
    return 0 if ok else EXIT_REJECTED


def _cmd_release(args):
    conn = connect(args.db)
    ok = release(conn, args.resource, args.holder)
    print(json.dumps({"released": ok, "resource": args.resource}, ensure_ascii=False, indent=2))
    return 0 if ok else EXIT_REJECTED


def _cmd_status(args):
    conn = connect(args.db)
    row = conn.execute(
        "SELECT holder, fence, acquired_at, expires_at FROM resource_leases WHERE resource=?",
        (args.resource,),
    ).fetchone()
    cur = conn.execute(
        "SELECT fence FROM resource_fences WHERE resource=?", (args.resource,)
    ).fetchone()
    payload = {
        "resource": args.resource,
        "held": bool(row),
        "holder": row[0] if row else None,
        "lease_fence": row[1] if row else None,
        "max_fence": int(cur[0]) if cur else 0,
        "expires_at": row[3] if row else None,
        "expired": bool(row and float(row[3]) < _now()),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_protect(args):
    conn = connect(args.db)
    conn.execute(
        "INSERT INTO protected_resources(resource, note, created_at) VALUES(?,?,?) "
        "ON CONFLICT(resource) DO UPDATE SET note=excluded.note",
        (args.resource, args.note, _now()),
    )
    print(json.dumps({"protected": args.resource, "note": args.note}, ensure_ascii=False, indent=2))
    return 0


def _cmd_fenced_write(args):
    conn = connect(args.db)
    if args.content_file:
        content = Path(args.content_file).read_text(encoding="utf-8", errors="replace")
    elif args.content is not None:
        content = args.content
    else:
        content = sys.stdin.read()
    ok, why = fenced_write(conn, args.resource, args.fence, args.holder, args.target, content)
    print(json.dumps({"written": ok, "target": args.target, "fence": args.fence,
                      "detail": why}, ensure_ascii=False, indent=2))
    return 0 if ok else EXIT_REJECTED


def _cmd_fenced_read(args):
    conn = connect(args.db)
    ok, why, data = fenced_read(conn, args.resource, args.fence, args.holder, args.target)
    payload = {"read": ok, "detail": why}
    if ok and args.emit_content:
        payload["content"] = data
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else EXIT_REJECTED


def _cmd_guard(args):
    """Acquire, run a command, release. Exit 3 without running if busy."""
    conn = connect(args.db)
    holder = args.holder or default_holder()
    fence, busy = acquire(conn, args.resource, holder, args.ttl, wait=args.wait)
    if fence is None:
        print(json.dumps({"acquired": False, "resource": args.resource, **busy},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return EXIT_BUSY
    try:
        proc = subprocess.run(args.command)
        rc = proc.returncode
    finally:
        release(conn, args.resource, holder)
    print(json.dumps({"acquired": True, "fence": fence, "command_rc": rc},
                     ensure_ascii=False, indent=2))
    return rc


def _cmd_list(args):
    conn = connect(args.db)
    rows = conn.execute(
        "SELECT l.resource, l.holder, l.fence, l.expires_at, "
        "       COALESCE(f.fence, l.fence) "
        "FROM resource_leases l LEFT JOIN resource_fences f ON f.resource=l.resource"
    ).fetchall()
    out = []
    for r in rows:
        out.append({"resource": r[0], "holder": r[1], "lease_fence": r[2],
                    "max_fence": r[4], "expires_at": r[3],
                    "expired": float(r[3]) < _now()})
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def build_parser():
    ap = argparse.ArgumentParser(description="Resource-scoped fenced lease")
    ap.add_argument("--db", default=None, help="lease db path (default ~/.hermes/state/resource_leases.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("acquire")
    p.add_argument("resource")
    p.add_argument("--ttl", type=float, default=300.0)
    p.add_argument("--wait", type=float, default=0.0,
                   help="seconds to wait for the current holder before refusing")
    p.add_argument("--holder", default=None)
    p.set_defaults(func=_cmd_acquire)

    p = sub.add_parser("renew")
    p.add_argument("resource")
    p.add_argument("--holder", required=True)
    p.add_argument("--ttl", type=float, default=300.0)
    p.set_defaults(func=_cmd_renew)

    p = sub.add_parser("release")
    p.add_argument("resource")
    p.add_argument("--holder", required=True)
    p.set_defaults(func=_cmd_release)

    p = sub.add_parser("status")
    p.add_argument("resource")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("protect")
    p.add_argument("resource")
    p.add_argument("--note", default="")
    p.set_defaults(func=_cmd_protect)

    p = sub.add_parser("fenced-write")
    p.add_argument("resource")
    p.add_argument("--fence", type=int, required=True)
    p.add_argument("--holder", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--content", default=None)
    p.add_argument("--content-file", default=None)
    p.set_defaults(func=_cmd_fenced_write)

    p = sub.add_parser("fenced-read")
    p.add_argument("resource")
    p.add_argument("--fence", type=int, required=True)
    p.add_argument("--holder", required=True)
    p.add_argument("--target", default=None)
    p.add_argument("--emit-content", action="store_true")
    p.set_defaults(func=_cmd_fenced_read)

    p = sub.add_parser("guard")
    p.add_argument("resource")
    p.add_argument("--ttl", type=float, default=300.0)
    p.add_argument("--wait", type=float, default=0.0)
    p.add_argument("--holder", default=None)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(func=_cmd_guard)

    p = sub.add_parser("list")
    p.set_defaults(func=_cmd_list)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    import subprocess  # noqa: E402  (only needed by `guard`)
    sys.exit(main())
