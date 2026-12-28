#!/usr/bin/env python3
"""Audit cross-job resource contention among Hermes agent-type cron jobs.

Finds the gap a per-job "already running" guard cannot cover: two *different*
jobs writing the same shared file at the same time.

Three probes:
  1. SHARED RESOURCES   -- which paths appear in more than one agent job prompt
  2. PROTECTION STATUS  -- is each shared resource under a fenced lease?
  3. NAIVE RMW         -- python files that read-then-write a JSON file with no
                           lock and no atomic replace (the actual defect site)

Usage:
  python3 cron_resource_audit.py [--json] [--jobs PATH] [--db PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path

HOME = Path.home()
DEFAULT_JOBS = HOME / ".hermes" / "cron" / "jobs.json"
DEFAULT_DB = HOME / ".hermes" / "state" / "resource_leases.db"

# A path is "shared mutable state" if it is a file the job writes or mutates.
STATE_SUFFIXES = (".json", ".md", ".db", ".yaml", ".yml", ".txt")

# Paths that are per-run by construction (date-stamped) or pure logs.
NOISE = re.compile(r"(reports/(daily|weekly)/|logs/heartbeat|cache/scratch)")

PATH_RE = re.compile(r"(?:~|/home/saber)/[A-Za-z0-9_./一-鿿-]*")


def norm(path: str) -> str:
    if path.startswith("~"):
        return str(HOME) + path[1:]
    return path


def is_state_path(path: str) -> bool:
    if NOISE.search(path):
        return False
    if "YYYY" in path:
        return False
    if path.endswith(STATE_SUFFIXES):
        return True
    return False


def load_jobs(path: Path):
    """Load a jobs store, tolerating a missing or malformed file.

    A corrupted jobs.json must not take the auditor down: an auditor that
    crashes on bad input reports nothing, which is indistinguishable from
    "no problems found".
    """
    try:
        raw = path.read_bytes().decode("utf-8", "replace")
    except OSError:
        return []
    try:
        data = json.loads(raw, strict=False)
    except (json.JSONDecodeError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("jobs", [])
    if not isinstance(data, list):
        return []
    return [j for j in data if isinstance(j, dict)]


def agent_jobs(jobs):
    return [j for j in jobs if not j.get("no_agent")]


# ── effective resources ───────────────────────────────────────────────────
# A prompt names a TOOL, not the file the tool ends up writing. Two jobs that
# both say "call agent_core.py learning" collide on
# logs/learning_<date>.json even though their prompt paths differ.
#
# Literal path matching therefore reports FALSE NEGATIVES on exactly the
# collisions that hurt most. Model the resource a writer actually touches.
#
# Keys MUST be absolute: prompts are normalised to absolute paths before
# lookup, so a "~/" key would never match.
WRITER_ALIASES = {
    f"{HOME}/.hermes/self-improvement/agent_core.py": [
        f"{HOME}/.hermes/self-improvement/logs/learning_<date>.json",
        f"{HOME}/.hermes/self-improvement/logs/improvements_<date>.json",
        f"{HOME}/.hermes/self-improvement/logs/success_<date>.json",
        f"{HOME}/.hermes/self-improvement/logs/failure_<date>.json",
    ],
    f"{HOME}/.hermes/self-improvement/research_queue.json": [
        f"{HOME}/.hermes/self-improvement/research_queue.json",
    ],
}

# A job that writes skills into the deployed tree collides with any other job
# that deploys into the same tree, even when the source paths differ.
TREE_ALIASES = {
    f"{HOME}/.hermes/skills/": f"{HOME}/.hermes/skills/",
    f"{HOME}/dotfiles/skills/": f"{HOME}/.hermes/skills/",
}


def effective_resources(prompt: str):
    """Map the paths a prompt names to the resources it actually writes.

    Alias resolution must run BEFORE the state-path filter: the paths that
    matter most (a writer script, a skill tree) are not themselves state
    files, they are proxies for state files.
    """
    out = set()
    for raw in PATH_RE.findall(prompt):
        path = norm(raw).rstrip(".,;:)")
        alias = TREE_ALIASES.get(path)
        if alias:
            out.add(alias)
            continue
        resolved = WRITER_ALIASES.get(path)
        if resolved:
            out.update(resolved)
            continue
        if is_state_path(path):
            out.add(path)
    return out


def collect_shared(jobs):
    """resource -> set of job names that touch it."""
    shared = {}
    for job in jobs:
        prompt = job.get("prompt") or ""
        name = job.get("name") or job.get("id")
        for res in effective_resources(prompt):
            shared.setdefault(res, set()).add(name)
    return {k: sorted(v) for k, v in shared.items() if len(v) > 1}


def protected_resources(db_path: Path):
    if not db_path.exists():
        return set()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        rows = conn.execute("SELECT resource FROM protected_resources").fetchall()
        conn.close()
        return {r[0] for r in rows}
    except Exception:
        return set()


NAIVE_RMW_DIRS = [
    HOME / ".hermes" / "self-improvement",
    HOME / ".hermes" / "scripts",
]

# A file is a naive-RMW candidate when it writes JSON-ish state but shows no
# sign of a lock or an atomic replace.
LOCK_MARKERS = (
    "flock", "fcntl", "LOCK_EX", "lockf", "os.replace", "os.rename",
    "tempfile", "resource_lease", "BEGIN IMMEDIATE", "atomic",
)


def scan_naive_rmw(dirs):
    findings = []
    for base in dirs:
        if not base.exists():
            continue
        for py in base.rglob("*.py"):
            if "__pycache__" in py.parts:
                continue
            try:
                text = py.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            writes = ("write_text(" in text) or ("json.dump(" in text and "open(" in text)
            reads = "read_text(" in text or "read_json(" in text
            if not (writes and reads):
                continue
            if any(marker in text for marker in LOCK_MARKERS):
                continue
            findings.append(str(py))
    return findings


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--jobs", default=str(DEFAULT_JOBS))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()

    jobs = load_jobs(Path(args.jobs))
    agents = agent_jobs(jobs)
    shared = collect_shared(agents)
    protected = protected_resources(Path(args.db))
    naive = scan_naive_rmw(NAIVE_RMW_DIRS)

    unprotected = {k: v for k, v in shared.items() if k not in protected}

    report = {
        "agent_jobs": len(agents),
        "shared_resources": len(shared),
        "unprotected_shared_resources": len(unprotected),
        "shared_detail": {k: v for k, v in sorted(shared.items())},
        "unprotected_detail": {k: v for k, v in sorted(unprotected.items())},
        "naive_rmw_candidates": naive,
        "naive_rmw_count": len(naive),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 68)
    print("Cron cross-job resource contention audit")
    print("=" * 68)
    print(f"agent-type jobs:            {len(agents)}")
    print(f"shared resources:           {len(shared)}")
    print(f"unprotected shared:         {len(unprotected)}")
    print(f"naive read-modify-write:    {len(naive)} file(s)")
    print()
    print("-- shared resources (touched by >1 agent job) --")
    for path, names in sorted(shared.items()):
        mark = "OK " if path in protected else "GAP"
        print(f"  [{mark}] {path}")
        print(f"        jobs: {', '.join(names)}")
    print()
    print("-- naive read-modify-write candidates (no lock, no atomic replace) --")
    for f in naive:
        print(f"  {f}")
    print()
    print("Remediation: resource_lease.py acquire -> fenced-write -> release")
    print(f"  python3 {Path(__file__).with_name('resource_lease.py')} acquire <resource> --ttl 300")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
