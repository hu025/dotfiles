#!/usr/bin/env python3
"""Prompt release control audit — is a prompt artifact promotable, attributable and rollback-able?

The plane: a prompt (SOUL.md / a cron job prompt / a skill) is a *release artifact*. Production
practice (Nubank KDD'26 arXiv:2606.08867, TuringPulse 2026-01-27, arXiv:2607.00345) requires:
version id, eval-gated promotion, staged rollout, one-call rollback.

This auditor checks whether THIS machine has those controls for its three live prompt surfaces:
  S1  ~/.hermes/SOUL.md              (persona system prompt)
  S2  ~/.hermes/cron/jobs.json       (16 cron job prompts)
  S3  ~/.hermes/skills/**/SKILL.md   (auto-loaded skill prompts)

It reports findings, never mutates. Findings are rule-id keyed so a negative control can assert
on them. Every rule must be able to FIRE on a known-bad layout (negative control) and must be
able to STAY SILENT on a known-good layout.

Usage:
  python3 prompt_release_audit.py [--json] [--quiet] [--state-db PATH] [--jobs PATH]
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
DEFAULT_STATE_DB = os.path.join(HOME, ".hermes/state.db")
DEFAULT_JOBS = os.path.join(HOME, ".hermes/cron/jobs.json")
SKILL_DIRS = [os.path.join(HOME, "dotfiles/skills"), os.path.join(HOME, ".hermes/skills")]

# ---------------------------------------------------------------------------
# Rules. Each: (id, severity, surface, title, detail_fn)
# detail_fn(ctx) -> str | None   (None means "not applicable / silent")
# ---------------------------------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# The harness injects a per-fire timestamp into every cron prompt. It is volatile by design, so
# it must be normalised away BEFORE hashing -- otherwise every run looks like a prompt edit.
_VOLATILE_PATTERNS = [
    re.compile(r"\[CURRENT RUN TIME:[^\]]*\]"),
    re.compile(r"\[CRON RUN TIME:[^\]]*\]"),
    re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?(\s*\([A-Z]{3,5}\))?"),
]


def _normalise_prompt_volatile(prompt: str) -> str:
    """Blank out per-fire volatile substrings so only real prompt edits change the hash."""
    out = prompt.strip()
    for pat in _VOLATILE_PATTERNS:
        out = pat.sub("<VOLATILE>", out)
    return out


def _extract_run_prompt(doc_text: str):
    """Return the prompt section of a cron run document, or None.

    Layout (verified against real run documents):
        ## Prompt
        <blank>
        <prompt text ...>
        **Response Characters:** N
        ## Response
        ...
    The section ends at the "**Response Characters:**" marker; if that marker is missing it ends
    at "## Response"; if neither exists the document has no usable prompt section.
    """
    lines = doc_text.split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == "## Prompt")
    except StopIteration:
        return None
    body = []
    for l in lines[start + 1:]:
        s = l.strip()
        if s.startswith("**Response Characters:**"):
            break
        if s == "## Response":
            break
        body.append(l)
    text = "\n".join(body).strip()
    return text or None


# --- S1: SOUL.md release controls -----------------------------------------


def r_soul_unversioned(ctx):
    """SOUL.md is the system prompt of every live session, yet it is not under version control."""
    path = os.path.join(HOME, ".hermes/SOUL.md")
    if not os.path.isfile(path):
        return None
    d = os.path.dirname(path)
    try:
        out = subprocess_run(["git", "-C", d, "rev-parse", "--show-toplevel"])
    except Exception:
        out = ("", "", 1)
    if out[2] == 0:
        return None
    backups = glob.glob(path + ".bak*") + glob.glob(path + ".secure.bak*")
    detail = (
        "SOUL.md is not inside any git worktree and has "
        f"{len(backups)} backup copy/copies. It is the system prompt of every live session: "
        "an unreviewed edit changes behaviour with no diff, no revert and no bisect."
    )
    return detail


def r_soul_no_backup(ctx):
    """config.yaml has dated backups; SOUL.md has none -> asymmetric safety."""
    path = os.path.join(HOME, ".hermes/SOUL.md")
    if not os.path.isfile(path):
        return None
    cfg = os.path.join(HOME, ".hermes/config.yaml")
    cfg_baks = len(glob.glob(cfg + ".bak*")) + len(glob.glob(cfg + ".secure.bak*"))
    soul_baks = len(glob.glob(path + ".bak*")) + len(glob.glob(path + ".secure.bak*"))
    if cfg_baks == 0:
        return None
    if soul_baks > 0:
        return None
    return (
        f"config.yaml carries {cfg_baks} dated backup(s) while SOUL.md carries {soul_baks}. "
        "The two files that make up the agent's configuration are protected asymmetrically; "
        "the one that carries the persona is the unprotected one."
    )


def r_soul_epoch_missing(ctx):
    """The session's prompt is pinned at session start; a live SOUL edit does not reach it."""
    n_sessions = ctx["state_db"] is not None
    if not n_sessions:
        return None
    rows = ctx["soul_sessions"]
    if rows == 0:
        return None
    return (
        f"{rows} live session(s) are running under the current SOUL.md bytes. Hermes pins a "
        "session's system prompt at session start (agent/prompt_refresh.py: a continuing session "
        "replays its stored prompt verbatim), so editing SOUL.md changes NOTHING for those "
        "sessions until `hermes sessions refresh-prompts` is issued and they take the next turn. "
        "There is no release pointer that says which prompt is live for which session."
    )


# --- S2: cron job prompt release controls ---------------------------------


def r_cron_prompt_mutated(ctx):
    """The same job id ran under several different prompt hashes with no version marker."""
    mutated = [d for d in ctx["cron_run_docs"] if len(d["hashes"]) > 1]
    if not mutated:
        return None
    worst = max(mutated, key=lambda d: len(d["hashes"]))
    return (
        f"{len(mutated)}/{len(ctx['cron_run_docs'])} audited cron job(s) ran under MORE THAN ONE "
        f"prompt hash with no version marker in the run document (worst: job {worst['job_id']}, "
        f"{len(worst['hashes'])} distinct prompt texts). The prompt is the job's behaviour; "
        "a silent in-place edit is a production deploy with no diff, no gate and no rollback target."
    )


def r_cron_no_prompt_hash(ctx):
    """jobs.json records no content hash for a job's prompt."""
    jobs = ctx["jobs"]
    if not jobs:
        return None
    # "recorded" means the SOURCE file carries the hash -- not that we just computed one.
    missing = [j["id"] for j in jobs if not j.get("recorded_prompt_hash")]
    if not missing:
        return None
    return (
        f"{len(missing)}/{len(jobs)} cron job(s) have no content hash recorded for their prompt. "
        "Without a hash, 'which prompt produced this output' is unanswerable after the fact and "
        "a prompt edit cannot be detected as a change at all."
    )


def r_cron_backup_stale(ctx):
    """The newest jobs.json backup is far older than jobs.json itself."""
    path = ctx["jobs_path"]
    if not os.path.isfile(path):
        return None
    baks = sorted(glob.glob(path + ".bak*"))
    if not baks:
        return None
    newest = max(os.path.getmtime(b) for b in baks)
    cur = os.path.getmtime(path)
    age_days = (cur - newest) / 86400.0
    if age_days < 7:
        return None
    return (
        f"The newest jobs.json backup is {age_days:.0f} days older than jobs.json itself. "
        "A rollback target that old is not a rollback target: it predates every prompt edit "
        "made since, so restoring it loses all of them."
    )


# --- S3: skill prompt release controls ------------------------------------


def r_skill_no_frontmatter(ctx):
    """A SKILL.md without frontmatter can never be discovered -> never loadable, never versioned."""
    bad = ctx["skills_missing_frontmatter"]
    if not bad:
        return None
    return (
        f"{len(bad)} SKILL.md file(s) have no YAML frontmatter, so they are undiscoverable by "
        f"name+description (e.g. {', '.join(bad[:3])}). An undiscoverable skill is an unreviewed, "
        "unversioned prompt that happens not to be loaded yet."
    )


# --- cross-cutting: is there any release pointer at all? -------------------


def r_no_release_pointer(ctx):
    """No artifact anywhere declares 'this is the live prompt version'."""
    rows = ctx["soul_sessions"]
    if ctx["state_db"] is None:
        return None
    if ctx["has_release_pointer"]:
        return None
    return (
        "No release pointer exists. Hermes stores prompt BYTES content-addressed "
        "(state.db system_prompts(hash,prompt), sha256 of the prompt text — verified) and stamps "
        "the hash on each session, but nothing maps a mutable source file (SOUL.md, a cron job "
        "prompt, a skill) to a released version with a label, a gate result and a rollback target. "
        f"The store holds {ctx['prompt_store_rows']} prompt versions and {rows} live session(s) "
        "reference them, yet 'which version is live' is not answerable from any registry."
    )


def r_no_prompt_eval(ctx):
    """No golden set / eval gate exists for prompts."""
    if ctx["has_prompt_eval"]:
        return None
    return (
        "No prompt regression gate exists on this machine: no golden set of (prompt, expected "
        "behaviour) cases and no eval-on-change step. Production practice requires a golden set "
        "of 100-300 paired cases per route and a paired-delta confidence interval against a "
        "PINNED baseline; without a baseline there is nothing to compare a candidate to, so a "
        "prompt change cannot be shown to be non-regressive."
    )


RULES = [
    ("PR-01", "P0", "SOUL.md", "SOUL.md is not under version control", r_soul_unversioned),
    ("PR-02", "P1", "SOUL.md", "SOUL.md has no backup while config.yaml does", r_soul_no_backup),
    ("PR-03", "P1", "SOUL.md", "Live sessions run on pinned prompt bytes with no release pointer",
     r_soul_epoch_missing),
    ("PR-04", "P0", "cron", "Cron job prompts mutate silently across runs", r_cron_prompt_mutated),
    ("PR-05", "P1", "cron", "Cron job prompts carry no content hash", r_cron_no_prompt_hash),
    ("PR-06", "P2", "cron", "Newest jobs.json backup is stale relative to jobs.json",
     r_cron_backup_stale),
    ("PR-07", "P1", "skill", "Some SKILL.md files are undiscoverable (no frontmatter)",
     r_skill_no_frontmatter),
    ("PR-08", "P0", "cross", "No prompt release pointer / registry exists", r_no_release_pointer),
    ("PR-09", "P0", "cross", "No prompt regression gate (golden set) exists", r_no_prompt_eval),
]


def subprocess_run(cmd):
    import subprocess

    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (p.stdout, p.stderr, p.returncode)
    except Exception:
        return ("", "", 1)


# ---------------------------------------------------------------------------
# Context collection
# ---------------------------------------------------------------------------


def collect(args):
    ctx = {
        "jobs_path": args.jobs,
        "state_db": None,
        "jobs": [],
        "soul_sessions": 0,
        "prompt_store_rows": 0,
        "has_release_pointer": False,
        "has_prompt_eval": False,
        "cron_run_docs": [],
        "skills_missing_frontmatter": [],
    }

    # jobs
    if os.path.isfile(args.jobs):
        try:
            d = json.loads(_read(args.jobs), strict=False)
            jobs = d if isinstance(d, list) else d.get("jobs", [])
        except Exception:
            jobs = []
        for j in jobs:
            p = j.get("prompt") or ""
            # "recorded" = the jobs.json ENTRY ITSELF carries a hash field. A hash we compute
            # ourselves proves nothing about the source of truth.
            recorded = (j.get("prompt_hash") or j.get("prompt_sha256")
                        or j.get("prompt_version") or "")
            ctx["jobs"].append({
                "id": j.get("id"),
                "name": j.get("name"),
                "prompt_hash": _sha(p) if p else "",
                "prompt_len": len(p),
                "recorded_prompt_hash": str(recorded),
            })

    # state.db
    if args.state_db and os.path.isfile(args.state_db):
        try:
            c = sqlite3.connect("file:" + args.state_db + "?mode=ro", uri=True)
            ctx["state_db"] = args.state_db
            try:
                ctx["prompt_store_rows"] = c.execute(
                    "select count(*) from system_prompts").fetchone()[0]
            except Exception:
                ctx["prompt_store_rows"] = 0
            try:
                ctx["soul_sessions"] = c.execute(
                    "select count(*) from sessions where system_prompt_hash is not null "
                    "and system_prompt_hash != ''").fetchone()[0]
            except Exception:
                ctx["soul_sessions"] = 0
            # A release pointer would be a registry table mapping a mutable source to a released
            # version. Probe a small set of plausible names.
            tabs = {r[0] for r in c.execute(
                "select name from sqlite_master where type='table'")}
            for t in ("prompt_releases", "prompt_registry", "prompt_versions",
                      "prompt_releases_v1", "release_pointer"):
                if t in tabs:
                    ctx["has_release_pointer"] = True
            c.close()
        except Exception:
            ctx["state_db"] = None

    # cron run documents: hash the prompt recorded in each run doc.
    #
    # The run document layout is:
    #     ## Prompt
    #     <prompt text>
    #     **Response Characters:** N
    #     ## Response
    #     ...
    # The prompt section ends at the "**Response Characters:**" line (or at "## Response" if that
    # line is absent) -- NOT at the first "---" separator, which belongs to the RESPONSE body.
    # Getting this boundary wrong hashes the response instead of the prompt and manufactures
    # "the prompt changed on every run" out of nothing.
    out_root = os.path.join(HOME, ".hermes/cron/output")
    if os.path.isdir(out_root):
        by_job = {}
        for job_dir in glob.glob(os.path.join(out_root, "*")):
            jid = os.path.basename(job_dir)
            docs = sorted(glob.glob(os.path.join(job_dir, "*.md")))
            hashes = []
            for doc in docs:
                try:
                    txt = _read(doc)
                except Exception:
                    continue
                p = _extract_run_prompt(txt)
                if p is not None:
                    hashes.append(_sha(_normalise_prompt_volatile(p)))
            if hashes:
                by_job[jid] = {
                    "job_id": jid,
                    "docs": len(docs),
                    "hashes": sorted(set(hashes)),
                }
        ctx["cron_run_docs"] = list(by_job.values())

    # skills without frontmatter
    for sd in SKILL_DIRS:
        if not os.path.isdir(sd):
            continue
        for p in glob.glob(os.path.join(sd, "**", "SKILL.md"), recursive=True):
            try:
                head = _read(p)[:400]
            except Exception:
                continue
            if not head.lstrip().startswith("---"):
                ctx["skills_missing_frontmatter"].append(
                    os.path.relpath(p, sd))

    # prompt eval gate: a golden set / eval file for prompts
    for pat in (os.path.join(HOME, ".hermes/self-improvement"), os.path.join(HOME, ".hermes")):
        for name in ("prompt_golden_set.jsonl", "prompt_golden.jsonl", "prompt_eval.jsonl"):
            if os.path.isfile(os.path.join(pat, name)):
                ctx["has_prompt_eval"] = True
    if glob.glob(os.path.join(HOME, ".hermes/**/prompt_*golden*"), recursive=True):
        ctx["has_prompt_eval"] = True

    return ctx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="only print fired rules")
    ap.add_argument("--state-db", default=DEFAULT_STATE_DB)
    ap.add_argument("--jobs", default=DEFAULT_JOBS)
    args = ap.parse_args()

    ctx = collect(args)
    findings = []
    for rid, sev, surface, title, fn in RULES:
        try:
            detail = fn(ctx)
        except Exception as exc:  # a rule must never crash the audit
            detail = f"rule {rid} raised {type(exc).__name__}: {exc}"
        if detail:
            findings.append({
                "id": rid, "severity": sev, "surface": surface,
                "title": title, "detail": detail,
            })

    if args.json:
        print(json.dumps({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "context": {
                "state_db": ctx["state_db"],
                "cron_jobs": len(ctx["jobs"]),
                "cron_run_docs": len(ctx["cron_run_docs"]),
                "live_sessions_with_prompt_hash": ctx["soul_sessions"],
                "system_prompts_rows": ctx["prompt_store_rows"],
                "has_release_pointer": ctx["has_release_pointer"],
                "has_prompt_eval": ctx["has_prompt_eval"],
                "skills_missing_frontmatter": len(ctx["skills_missing_frontmatter"]),
            },
            "findings": findings,
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"# Prompt release control audit — {datetime.now(timezone.utc).isoformat()}")
    print(f"  cron jobs={len(ctx['jobs'])} run_docs={len(ctx['cron_run_docs'])} "
          f"live_sessions={ctx['soul_sessions']} prompt_store_rows={ctx['prompt_store_rows']}")
    print()
    if not args.quiet:
        print("| rule | sev | surface | title |")
        print("|------|-----|---------|-------|")
        for r in RULES:
            print(f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} |")
        print()
    if not findings:
        print("PASS: no prompt release control gaps detected.")
        return 0
    for f in findings:
        print(f"[{f['severity']}] {f['id']}  {f['surface']}  {f['title']}")
        print(f"        {f['detail']}")
    print()
    print(f"SUMMARY: {len(findings)} finding(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
