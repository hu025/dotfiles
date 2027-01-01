#!/usr/bin/env python3
"""Retention economics auditor for the local Hermes stores.

Answers one question per check: *does this machine's own retention policy
actually reclaim the bytes it appears to reclaim?*

The important part is that every reclaim estimate is **reference counted**.
A store where 95% of sessions are old does NOT free 95% of the prompt
payload: prompts are shared between sessions (measured on this machine:
62.8% of prompts are referenced by more than one session, mean 4.03
sessions per prompt).  A prompt is only reclaimable when *every* session
naming it is reclaimable.

Read-only by construction: state.db is opened with mode=ro and nothing is
written anywhere.

Usage:
    python3 retention_economics_audit.py                     # audit the real box
    python3 retention_economics_audit.py --json              # machine readable
    python3 retention_economics_audit.py --root <dir>        # audit a fixture

Exit code is always 0: the audit reports findings, it does not gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

# --------------------------------------------------------------------------
# config reading: prefer PyYAML, fall back to a tolerant line scanner so the
# script stays self-contained (no third-party import required).
# --------------------------------------------------------------------------

def read_config(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        import yaml  # type: ignore

        loaded = yaml.safe_load(text)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass
    return _scan_config(text)


def _scan_config(text: str) -> dict:
    """Minimal two-level YAML scanner for `key:`/`  subkey: value` pairs.

    Only used when PyYAML is unavailable; good enough for the boolean and
    integer knobs this audit reads.
    """
    out: dict = {}
    top = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw.startswith((" ", "\t")) and ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if val == "":
                top = key
                out.setdefault(top, {})
            else:
                out[key] = _coerce(val)
                top = None
        elif top and ":" in line:
            key, _, val = line.partition(":")
            out[top][key.strip()] = _coerce(val.strip().strip('"').strip("'"))
    return out


def _coerce(val: str):
    if val.lower() in ("true", "yes", "on"):
        return True
    if val.lower() in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


# --------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------

def _ts(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def measure_state_db(db_path: Path, now: float) -> dict:
    out = {
        "exists": db_path.exists(),
        "bytes": db_path.stat().st_size if db_path.exists() else 0,
        "error": None,
    }
    if not db_path.exists():
        return out
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception as exc:  # pragma: no cover - defensive
        out["error"] = f"open failed: {exc}"
        return out
    try:
        out["tables"] = {
            r[0]: r[1]
            for r in conn.execute("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name")
        }
        out["freelist_pages"] = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        out["freelist_bytes"] = out["freelist_pages"] * page_size
        out["page_count"] = page_count
        out["page_size"] = page_size

        # --- prompts: bytes and how many rows actually carry the payload ---
        out["prompt_rows"] = 0
        out["prompt_bytes"] = 0
        out["prompt_max_bytes"] = 0
        try:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(prompt)),0), COALESCE(MAX(LENGTH(prompt)),0) "
                "FROM system_prompts"
            ).fetchone()
            out["prompt_rows"], out["prompt_bytes"], out["prompt_max_bytes"] = row
        except sqlite3.Error:
            pass

        # --- prompts with no referrer on EITHER reference channel ---
        # Hermes stores a stored-text hash in two columns: sessions.system_prompt_hash
        # and sessions.tool_names.  Checking only one channel produces phantom
        # orphans (measured: 52 phantom orphans -> 0 real ones).
        out["orphan_prompts"] = 0
        out["orphan_prompt_bytes"] = 0
        out["prompt_refs_by_system_prompt_hash"] = 0
        out["prompt_refs_by_tool_names"] = 0
        out["prompt_len_by_hash"] = {}
        try:
            out["prompt_len_by_hash"] = {
                h: l for h, l in conn.execute("SELECT hash, LENGTH(prompt) FROM system_prompts")
            }
        except sqlite3.Error:
            pass
        try:
            out["prompt_refs_by_system_prompt_hash"] = conn.execute(
                "SELECT COUNT(DISTINCT system_prompt_hash) FROM sessions "
                "WHERE system_prompt_hash IS NOT NULL"
            ).fetchone()[0]
            out["prompt_refs_by_tool_names"] = conn.execute(
                "SELECT COUNT(DISTINCT tool_names) FROM sessions "
                "WHERE tool_names IS NOT NULL AND tool_names != ''"
            ).fetchone()[0]
            rows = conn.execute(
                """
                SELECT p.hash, LENGTH(p.prompt)
                  FROM system_prompts p
                 WHERE NOT EXISTS (
                         SELECT 1 FROM sessions s
                          WHERE s.system_prompt_hash = p.hash
                             OR (s.tool_names IS NOT NULL AND s.tool_names = p.hash))
                """
            ).fetchall()
            out["orphan_prompts"] = len(rows)
            out["orphan_prompt_bytes"] = sum(r[1] for r in rows)
        except sqlite3.Error:
            pass

        # --- sessions and their age ---
        out["session_rows"] = 0
        out["sessions_older_than_days"] = {}
        try:
            rows = conn.execute(
                "SELECT started_at, ended_at, system_prompt_hash, tool_names FROM sessions"
            ).fetchall()
            out["session_rows"] = len(rows)
            age_buckets = {"7": 0, "30": 0, "90": 0, "180": 0}
            refs: dict = {}
            for started, ended, sph, tn in rows:
                t = _ts(ended) or _ts(started)
                age = (now - t) / 86400.0 if t is not None else 1e9
                for key in (7, 30, 90, 180):
                    if age > key:
                        age_buckets[str(key)] += 1
                for h in (sph, tn):
                    if h:
                        refs.setdefault(h, []).append(age)
            out["sessions_older_than_days"] = age_buckets
            out["prompt_refcount"] = {h: len(v) for h, v in refs.items()}
            out["max_refs_per_prompt"] = max((len(v) for v in refs.values()), default=0)
            out["shared_prompts"] = sum(1 for v in refs.values() if len(v) > 1)
            out["unique_referenced_prompts"] = len(refs)
            # Per-prompt: the OLDEST referencing session age.  A prompt is only
            # reclaimable when every session naming it is reclaimable, i.e. when
            # its OLDEST referrer is itself reclaimable.
            out["oldest_ref_age"] = {h: max(v) for h, v in refs.items()}
            # Per-prompt: the age of EVERY referencing session.  A prompt is only
            # reclaimable when ALL of its referrers are reclaimable.
            out["prompt_ref_ages"] = {h: list(v) for h, v in refs.items()}
            out["reclaim_at_90d"] = _reclaimable(refs, 90.0)
            out["reclaim_at_30d"] = _reclaimable(refs, 30.0)
        except sqlite3.Error:
            out["error"] = "session scan failed"
        return out
    except sqlite3.Error as exc:
        out["error"] = f"query failed: {exc}"
        return out
    finally:
        try:
            conn.close()
        except Exception:
            pass


def measure_checkpoint_store(root: Path, now: float) -> dict:
    out = {"exists": root.exists(), "bytes": 0, "files": 0, "bytes_last_7d": 0,
           "files_last_7d": 0, "bytes_last_30d": 0, "error": None}
    if not root.exists():
        return out
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                out["files"] += 1
                out["bytes"] += st.st_size
                age = (now - st.st_mtime) / 86400.0
                if age <= 7:
                    out["files_last_7d"] += 1
                    out["bytes_last_7d"] += st.st_size
                if age <= 30:
                    out["bytes_last_30d"] += st.st_size
    except OSError as exc:
        out["error"] = str(exc)
    out["bytes_per_day_last_7d"] = out["bytes_last_7d"] / 7.0
    out["projected_30d"] = out["bytes_per_day_last_7d"] * 30.0
    return out


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------

def build_findings(state: dict, ckpt: dict, cfg: dict, disk_free: int) -> dict:
    findings = []

    def add(cid, title, severity, ok, detail, evidence=None):
        findings.append({
            "id": cid, "title": title, "severity": severity,
            "status": "OK" if ok else severity,
            "detail": detail, "evidence": evidence or {},
        })

    sessions_cfg = cfg.get("sessions") or {}
    ckpt_cfg = cfg.get("checkpoints") or {}

    # C1 -- session auto-prune armed?
    auto_prune = sessions_cfg.get("auto_prune")
    add(
        "C1", "sessions.auto_prune armed", "GAP" if auto_prune is not True else "OK",
        auto_prune is True,
        "sessions.auto_prune=%r -> the retention policy that bounds state.db growth is %s"
        % (auto_prune, "ARMED" if auto_prune is True else "DISABLED"),
        {"auto_prune": auto_prune,
         "retention_days": sessions_cfg.get("retention_days"),
         "min_interval_hours": sessions_cfg.get("min_interval_hours")},
    )

    # C2 -- checkpoint auto-prune armed?
    ck_auto = ckpt_cfg.get("auto_prune")
    add(
        "C2", "checkpoints.auto_prune armed", "GAP" if ck_auto is not True else "OK",
        ck_auto is True,
        "checkpoints.auto_prune=%r -> checkpoint objects are never pruned (retention_days=%r)"
        % (ck_auto, ckpt_cfg.get("retention_days")),
        {"auto_prune": ck_auto, "retention_days": ckpt_cfg.get("retention_days"),
         "max_snapshots": ckpt_cfg.get("max_snapshots"),
         "store_bytes": ckpt.get("bytes"), "store_files": ckpt.get("files")},
    )

    # C3 -- is the heavy payload concentrated in one reclaimable place?
    db_bytes = state.get("bytes", 0) or 1
    prompt_bytes = state.get("prompt_bytes", 0) or 0
    share = prompt_bytes / db_bytes if db_bytes else 0.0
    heavy = share >= 0.20
    add(
        "C3", "prompt payload dominates the store", "GAP" if heavy else "OK", not heavy,
        "system_prompts holds %.1f MB across %d rows = %.1f%% of state.db (%.1f MB); "
        "max single prompt %d bytes"
        % (prompt_bytes / 1e6, state.get("prompt_rows", 0), share * 100,
           db_bytes / 1e6, state.get("prompt_max_bytes", 0)),
        {"prompt_bytes": prompt_bytes, "db_bytes": db_bytes, "share": share},
    )

    # C4 -- reference-counted reclaim vs the naive row-count estimate.
    # THIS is the signature check: the two must not be confused.
    na = state.get("sessions_older_than_days", {}).get("90", 0)
    total_sessions = state.get("session_rows", 0) or 0
    naive_share = (na / total_sessions) if total_sessions else 0.0
    reclaimable = _reference_counted_reclaim(state)
    true_share = (reclaimable["bytes"] / prompt_bytes) if prompt_bytes else 0.0
    divergence = abs(naive_share - true_share)
    mismatch = divergence > 0.10
    add(
        "C4", "reclaim estimate must be reference counted", "GAP" if mismatch else "OK",
        not mismatch,
        "naive \"%.1f%% of sessions are old -> %.1f%% of prompt bytes reclaimable\" vs "
        "reference-counted truth %.1f%% (%.1f MB). Divergence %.1f pp: prompts are shared "
        "(%d of %d prompts referenced by >1 session, max %d refs), so a session-row prune "
        "frees less than its row count suggests."
        % (naive_share * 100, naive_share * 100, true_share * 100,
           reclaimable["bytes"] / 1e6, divergence * 100,
           state.get("shared_prompts", 0), state.get("unique_referenced_prompts", 0),
           state.get("max_refs_per_prompt", 0)),
        {"naive_share": naive_share, "true_share": true_share,
         "divergence": divergence, "reclaimable_bytes": reclaimable["bytes"],
         "reclaimable_prompts": reclaimable["prompts"]},
    )

    # C5 -- orphan stored prompts (both reference channels checked).
    orphans = state.get("orphan_prompts", 0) or 0
    add(
        "C5", "no unreferenced stored prompts", "WARN" if orphans else "OK", orphans == 0,
        "%d stored prompts are referenced by no session on either channel (%.2f MB). "
        "Hermes prunes orphans, so a non-zero count means the prune has not run."
        % (orphans, state.get("orphan_prompt_bytes", 0) / 1e6),
        {"orphans": orphans, "bytes": state.get("orphan_prompt_bytes", 0),
         "refs_system_prompt_hash": state.get("prompt_refs_by_system_prompt_hash", 0),
         "refs_tool_names": state.get("prompt_refs_by_tool_names", 0)},
    )

    # C6 -- VACUUM headroom.  A zero freelist means VACUUM reclaims nothing:
    # rows must be DELETED first.  This is the single most common wrong belief.
    free_pages = state.get("freelist_bytes", 0) or 0
    dbb = state.get("bytes", 0) or 0
    freelist_share = (free_pages / dbb) if dbb else 0.0
    add(
        "C6", "VACUUM reclaim headroom", "INFO", True,
        "freelist=%d bytes (%.2f%% of the file). A VACUUM only compacts pages already "
        "free: at %.2f%% a VACUUM alone reclaims ~nothing -- rows must be deleted first."
        % (free_pages, freelist_share * 100, freelist_share * 100),
        {"freelist_bytes": free_pages, "share": freelist_share},
    )

    # C7 -- growth vs remaining disk.
    per_day = ckpt.get("bytes_per_day_last_7d", 0.0) or 0.0
    projected = ckpt.get("projected_30d", 0.0) or 0.0
    months_to_full = (disk_free / per_day / 30.4) if per_day > 0 else float("inf")
    tight = disk_free > 0 and per_day > 0 and (disk_free / per_day) < 180
    add(
        "C7", "checkpoint store growth vs free disk", "GAP" if tight else "OK", not tight,
        "checkpoint store grows %.2f MB/day (%.1f MB projected over 30d); free disk %.1f GB "
        "-> %.0f months of headroom at this rate"
        % (per_day / 1e6, projected / 1e6, disk_free / 1e9, months_to_full),
        {"bytes_per_day": per_day, "projected_30d": projected,
         "disk_free": disk_free, "months_to_full": months_to_full},
    )

    gaps = [f for f in findings if f["severity"] in ("GAP", "WARN")]
    return {
        "findings": findings,
        "summary": {
            "total": len(findings),
            "gaps": sum(1 for f in findings if f["severity"] == "GAP"),
            "warnings": sum(1 for f in findings if f["severity"] == "WARN"),
            "reclaimable_now_bytes": reclaimable["bytes"],
            "reclaimable_now_prompts": reclaimable["prompts"],
        },
    }


def _reclaimable(refs: dict, cutoff_days: float) -> dict:
    """Reference-counted reclaim for one age cutoff.

    A stored prompt is reclaimable only when EVERY session that names it (on
    either reference channel) is itself older than the cutoff.  Prompts are
    shared between sessions, so counting session rows overstates the reclaim.
    """
    prompts = 0
    sessions = 0
    for h, ages in refs.items():
        if ages and min(ages) > cutoff_days:   # every referrer is old
            prompts += 1
            sessions += len(ages)
    return {"prompts": prompts, "sessions": sessions}


def _reference_counted_reclaim(state: dict) -> dict:
    """Bytes reclaimable if every session older than the retention window goes.

    A stored prompt is reclaimable only when EVERY session that names it (on
    either reference channel) is itself reclaimable.
    """
    cutoff = state.get("retention_cutoff_days", 90)
    refs = state.get("prompt_ref_ages") or {}
    plen = state.get("prompt_len_by_hash") or {}
    if not refs:
        return {"bytes": 0, "prompts": 0}
    prompts = 0
    total = 0
    for h, ages in refs.items():
        if ages and min(ages) > cutoff:
            prompts += 1
            total += plen.get(h, 0)
    return {"bytes": total, "prompts": prompts}


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(Path.home() / ".hermes"),
                    help="Hermes home to audit (default: ~/.hermes)")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--retention-days", type=int, default=90,
                    help="age in days at which a session is reclaimable")
    args = ap.parse_args(argv)

    root = Path(args.root)
    now = time.time()
    state = measure_state_db(root / "state.db", now)
    ckpt = measure_checkpoint_store(root / "checkpoints", now)
    cfg = read_config(root / "config.yaml")
    try:
        st = os.statvfs(root)
        disk_free = st.f_bavail * st.f_frsize
    except OSError:
        disk_free = 0

    # Compute the reference-counted reclaim using the requested retention window.
    state["retention_cutoff_days"] = float(args.retention_days)
    report = build_findings(state, ckpt, cfg, disk_free)
    report["inputs"] = {
        "root": str(root),
        "state_db_bytes": state.get("bytes"),
        "checkpoint_bytes": ckpt.get("bytes"),
        "disk_free_bytes": disk_free,
        "retention_days": args.retention_days,
        "state_error": state.get("error"),
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    _render(report)
    return 0


def _render(report: dict) -> None:
    s = report["summary"]
    print("=" * 74)
    print("RETENTION ECONOMICS AUDIT")
    print("=" * 74)
    for f in report["findings"]:
        print("\n[%s] %s  -- %s" % (f["status"], f["id"], f["title"]))
        for line in _wrap(f["detail"], 72):
            print("      " + line)
    print("\n" + "-" * 74)
    print("gaps=%d warnings=%d  reclaimable now: %.1f MB across %d stored prompts"
          % (s["gaps"], s["warnings"], s["reclaimable_now_bytes"] / 1e6,
             s["reclaimable_now_prompts"]))
    print("-" * 74)


def _wrap(text: str, width: int):
    words = str(text).split()
    lines, cur = [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines


if __name__ == "__main__":
    sys.exit(main())
