#!/usr/bin/env python3
"""Agent config provenance audit — is the agent's effective config content-addressed?

Answers one question with local evidence: given a stored session (state.db) or a
cron output artifact, can you reconstruct *exactly* which prompt/config/skill
version produced it — and therefore attribute a behaviour change to a specific
edit?

Six checks (C1..C6). Each returns ENFORCED / GAP / INFO with the measured
number, never a bare pass/fail.

Usage:
    config_provenance_audit.py            # full audit
    config_provenance_audit.py --json     # machine-readable
    config_provenance_audit.py --quiet    # only GAP/ENFORCED lines

Exit code is always 0 (audit tool, not a gate). Read the report.
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys

HOME = os.path.expanduser("~")
HERMES = os.path.join(HOME, ".hermes")
DOTFILES = os.path.join(HOME, "dotfiles")
STATE_DB = os.path.join(HERMES, "state.db")
SKILL_ROOTS = [os.path.join(HERMES, "skills"), os.path.join(DOTFILES, "skills")]

# Keys whose *values* must never enter a fingerprint (config.yaml carries creds).
SECRET_KEY = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|passwd|credential|bearer|private[_-]?key|salt|webhook)"
)
# Lines that look like a live credential anywhere in a text file.
SECRET_LINE = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canonical_hash(path: str, redact: bool = True) -> str | None:
    """Content hash of a file. If redact, secret-looking values are masked first.

    Rationale: a fingerprint of a config file that contains live credentials is
    still a fingerprint of a secret-bearing artifact. Masking the secret VALUES
    (not the whole file) keeps the fingerprint change-sensitive for every
    meaningful edit while removing the secret material from the digest input.
    """
    try:
        raw = open(path, "rb").read()
    except OSError:
        return None
    if not redact:
        return sha256_bytes(raw)
    text = raw.decode("utf-8", errors="replace")
    out = []
    for line in text.splitlines(keepends=True):
        if SECRET_LINE.search(line):
            out.append("<redacted-secret-line>\n")
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            if SECRET_KEY.search(k):
                out.append(f"{k}: <redacted>\n")
                continue
        out.append(line)
    return sha256_bytes("".join(out).encode("utf-8"))


def git_tracked(rel_path: str) -> bool:
    try:
        r = subprocess.run(
            ["git", "-C", DOTFILES, "ls-files", "--error-unmatch", rel_path],
            capture_output=True, text=True, timeout=30,
        )
        return r.returncode == 0
    except Exception:
        return False


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    u = len(a | b)
    return len(a & b) / u if u else 1.0


def tokens(text: str) -> set:
    """Word tokens + CJK unigrams and bigrams.

    The bigram pass is not optional: with `[一-鿿]` unigrams only, a CJK
    document is tokenised correctly but a CJK *phrase* like "五粮液" is split
    into two singletons, so a two-character config edit shifts Jaccard far
    less than the same edit in English and the drift metric silently becomes
    English-only. Bigrams restore 2-char-word sensitivity.
    """
    t = text.lower()
    words = set(re.findall(r"[a-z0-9_]{2,}", t))
    cjk = set(re.findall(r"[一-鿿]", t))
    bigrams = set(re.findall(r"[一-鿿]{2}", t))
    return words | cjk | bigrams


# --------------------------------------------------------------------------
# C1  config fingerprint exists at all
# --------------------------------------------------------------------------
def c1_fingerprint_exists() -> dict:
    comps = {
        "SOUL.md": os.path.join(HERMES, "SOUL.md"),
        "memories/MEMORY.md": os.path.join(HERMES, "memories", "MEMORY.md"),
        "memories/USER.md": os.path.join(HERMES, "memories", "USER.md"),
        "config.yaml": os.path.join(HERMES, "config.yaml"),
    }
    parts = {}
    for name, path in comps.items():
        if os.path.exists(path):
            parts[name] = {
                "sha256_12": (canonical_hash(path) or "")[:12],
                "bytes": os.path.getsize(path),
                "git_tracked": git_tracked(os.path.relpath(path, HOME)),
            }
    combined = sha256_bytes(
        json.dumps({k: v["sha256_12"] for k, v in parts.items()}, sort_keys=True).encode()
    )[:12]
    return {
        "id": "C1",
        "name": "effective-config fingerprint exists",
        "status": "ENFORCED" if parts else "GAP",
        "components": parts,
        "combined_fingerprint_12": combined,
        "note": "Content hash computed over the components that actually steer the agent.",
    }


# --------------------------------------------------------------------------
# C2  is the config under version control?
# --------------------------------------------------------------------------
def c2_under_version_control() -> dict:
    targets = {
        "SOUL.md": os.path.join(HERMES, "SOUL.md"),
        "memories/MEMORY.md": os.path.join(HERMES, "memories", "MEMORY.md"),
        "memories/USER.md": os.path.join(HERMES, "memories", "USER.md"),
        "config.yaml": os.path.join(HERMES, "config.yaml"),
        "cron/jobs.json": os.path.join(HERMES, "cron", "jobs.json"),
    }
    tracked, untracked = [], []
    for name, path in targets.items():
        if not os.path.exists(path):
            continue
        rel = os.path.relpath(path, HOME)
        (tracked if git_tracked(rel) else untracked).append(name)
    return {
        "id": "C2",
        "name": "steering config is under version control",
        "status": "ENFORCED" if untracked == [] else "GAP",
        "tracked": tracked,
        "untracked": untracked,
        "note": "Untracked config cannot be diffed, reviewed, or rolled back.",
    }


# --------------------------------------------------------------------------
# C3  can a stored session be joined to a config version?
# --------------------------------------------------------------------------
def c3_session_lineage() -> dict:
    if not os.path.exists(STATE_DB):
        return {"id": "C3", "name": "session -> config version lineage",
                "status": "INFO", "note": "state.db absent"}
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    cur = con.cursor()
    try:
        cols = [r[1] for r in cur.execute("pragma table_info(sessions)")]
        total = cur.execute("select count(*) from sessions").fetchone()[0]
        version_cols = [
            c for c in cols
            if any(k in c.lower() for k in ("config_version", "prompt_version", "agent_version", "commit"))
        ]
        git_cols = [c for c in cols if c.lower().startswith("git")]
        git_populated = {
            c: cur.execute(f"select count(*) from sessions where {c} is not null and {c}!=''").fetchone()[0]
            for c in git_cols
        }
        sph = cur.execute(
            "select count(*) from sessions where system_prompt_hash is not null and system_prompt_hash!=''"
        ).fetchone()[0]
        distinct_sph = cur.execute("select count(distinct system_prompt_hash) from sessions").fetchone()[0]
    finally:
        con.close()
    linked = any(v > 0 for v in git_populated.values()) or bool(version_cols)
    return {
        "id": "C3",
        "name": "session -> config version lineage",
        "status": "ENFORCED" if linked else "GAP",
        "sessions_total": total,
        "sessions_with_system_prompt_hash": sph,
        "distinct_system_prompt_hash": distinct_sph,
        "config_version_columns": version_cols,
        "git_columns_populated": git_populated,
        "note": (
            "system_prompt_hash identifies the *rendered* prompt, which is "
            "re-derived per turn from memory + persona + skill index; it is not "
            "a pointer to an editable config version."
        ),
    }


# --------------------------------------------------------------------------
# C4  skill body drift: visible to the prompt hash or invisible?
# --------------------------------------------------------------------------
def c4_skill_body_drift() -> dict:
    """A skill's *description* is in the system prompt; its *body* is not.

    So editing a skill body does NOT move system_prompt_hash — the change is
    invisible to prompt-level provenance. Detect this by comparing the
    description-index fingerprint against the body fingerprint.
    """
    idx_parts, body_parts = [], []
    n = 0
    for root in SKILL_ROOTS:
        for p in glob.glob(os.path.join(root, "**", "SKILL.md"), recursive=True):
            try:
                txt = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            n += 1
            desc = ""
            m = re.search(r"(?m)^description:\s*(.+)$", txt)
            if m:
                desc = m.group(1).strip()
            name = ""
            m2 = re.search(r"(?m)^name:\s*(.+)$", txt)
            if m2:
                name = m2.group(1).strip()
            idx_parts.append(f"{name}\t{desc}")
            body_parts.append(f"{name}\t{txt}")
    idx_hash = sha256_bytes("\n".join(sorted(idx_parts)).encode())[:12]
    body_hash = sha256_bytes("\n".join(sorted(body_parts)).encode())[:12]
    return {
        "id": "C4",
        "name": "skill body changes are attributable",
        "status": "GAP",
        "skill_files_scanned": n,
        "description_index_fingerprint_12": idx_hash,
        "full_body_fingerprint_12": body_hash,
        "note": (
            "The system prompt embeds only skill name+description. A body-only "
            "edit leaves the prompt hash unchanged, so prompt-level provenance "
            "cannot attribute behaviour to it. Body-level fingerprints are needed."
        ),
    }


# --------------------------------------------------------------------------
# C5  duplicate config propagation (paper §7 analogue)
# --------------------------------------------------------------------------
def c5_duplicate_propagation() -> dict:
    per_root = {}
    all_hashes = collections.defaultdict(list)
    for root in SKILL_ROOTS:
        files = glob.glob(os.path.join(root, "**", "SKILL.md"), recursive=True)
        d = collections.defaultdict(list)
        for p in files:
            try:
                d[sha256_bytes(open(p, "rb").read())].append(p)
            except OSError:
                continue
        dup_files = sum(len(v) for v in d.values() if len(v) > 1)
        per_root[os.path.relpath(root, HOME)] = {
            "files": len(files),
            "distinct": len(d),
            "files_in_duplicate_group": dup_files,
            "pct_files_in_duplicate_group": round(dup_files / len(files) * 100, 2) if files else 0.0,
        }
        for h, ps in d.items():
            all_hashes[h].extend(ps)
    total_files = sum(v["files"] for v in per_root.values())
    total_distinct = len(all_hashes)
    redundant = total_files - total_distinct
    # how much redundancy is the intentional dotfiles<->runtime mirror vs real intra-root dupes?
    intra = sum(v["files_in_duplicate_group"] for v in per_root.values())
    return {
        "id": "C5",
        "name": "agent-config duplicate propagation",
        "status": "INFO",
        "per_root": per_root,
        "total_files": total_files,
        "total_distinct_content": total_distinct,
        "redundant_copies": redundant,
        "pct_redundant_vs_distinct": round((total_files - total_distinct) / total_files * 100, 2) if total_files else 0.0,
        "note": (
            "Read per_root before quoting the headline: most redundancy is the "
            "intentional dotfiles->runtime mirror, NOT undeclared propagation. "
            "Intra-root duplication is the real signal."
        ),
    }


# --------------------------------------------------------------------------
# C6  prompt-hash stability: does the hash churn every turn?
# --------------------------------------------------------------------------
def c6_hash_churn() -> dict:
    if not os.path.exists(STATE_DB):
        return {"id": "C6", "name": "prompt-hash churn", "status": "INFO"}
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    cur = con.cursor()
    try:
        rows = cur.execute(
            "select rowid, hash, prompt from system_prompts order by rowid"
        ).fetchall()
        sessions_by_hash = dict(
            cur.execute(
                "select system_prompt_hash, count(*) from sessions "
                "where system_prompt_hash!='' group by 1"
            ).fetchall()
        )
    finally:
        con.close()
    if len(rows) < 2:
        return {"id": "C6", "name": "prompt-hash churn", "status": "INFO"}
    prev, prev_rid = None, None
    js = []
    for rid, h, p in rows:
        t = tokens(p)
        if prev is not None:
            js.append((prev_rid, rid, jaccard(prev, t)))
        prev, prev_rid = t, rid
    vals = [j for _, _, j in js]
    buckets = {
        "low_j>=0.95": sum(1 for v in vals if v >= 0.95),
        "mid_0.80-0.95": sum(1 for v in vals if 0.80 <= v < 0.95),
        "med_0.60-0.80": sum(1 for v in vals if 0.60 <= v < 0.80),
        "high_j<0.60": sum(1 for v in vals if v < 0.60),
    }
    distinct_hashes = len({h for _, h, _ in rows})
    n_sessions = sum(sessions_by_hash.values())
    return {
        "id": "C6",
        "name": "prompt-hash churn (is the hash a usable config version?)",
        "status": "GAP",
        "stored_prompts": len(rows),
        "distinct_hashes": distinct_hashes,
        "sessions_total": n_sessions,
        "mean_jaccard": round(sum(vals) / len(vals), 4),
        "median_jaccard": round(sorted(vals)[len(vals) // 2], 4),
        "drift_buckets": buckets,
        "note": (
            "A config version must be stable; this hash is not. It re-derives "
            "whenever MEMORY/USER/persona/skill-index change, so N sessions "
            "map to N hashes with no edit in between. Use it for "
            "reconstruct-what-ran, NOT for 'which version shipped'."
        ),
    }


def run() -> dict:
    checks = [
        c1_fingerprint_exists(),
        c2_under_version_control(),
        c3_session_lineage(),
        c4_skill_body_drift(),
        c5_duplicate_propagation(),
        c6_hash_churn(),
    ]
    return {
        "checks": checks,
        "gaps": [c["id"] for c in checks if c["status"] == "GAP"],
        "summary": {c["id"]: c["status"] for c in checks},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    report = run()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("=" * 72)
    print("AGENT CONFIG PROVENANCE AUDIT")
    print("=" * 72)
    for c in report["checks"]:
        if args.quiet and c["status"] == "INFO":
            continue
        print(f"\n[{c['status']:8s}] {c['id']}  {c['name']}")
        for k, v in c.items():
            if k in ("id", "name", "status", "note"):
                continue
            s = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            if len(s) > 400:
                s = s[:400] + " …"
            print(f"           {k}: {s}")
        if c.get("note"):
            print(f"           → {c['note']}")
    print("\n" + "=" * 72)
    print("gaps:", ", ".join(report["gaps"]) or "(none)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
