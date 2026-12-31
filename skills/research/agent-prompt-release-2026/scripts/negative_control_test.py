#!/usr/bin/env python3
"""Negative control for prompt_release_audit.py.

An auditor that cannot fire on a known-bad layout is worthless -- it would report "no gaps"
forever. This control builds SYNTHETIC layouts (bad and good) and asserts:

  NC1  a bad layout FIRES the expected rule ids
  NC2  a good layout is SILENT on those same rule ids
  NC3  the prompt-extraction boundary is right (a response-only change must NOT change the
       prompt hash; a prompt change MUST)
  NC4  volatile per-fire timestamps do NOT create spurious prompt drift
  NC5  a corrupted/absent state.db does not crash the audit and does not fabricate findings

Every case is asserted. A failure prints which invariant broke.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "prompt_release_audit.py")

spec = importlib.util.spec_from_file_location("pra", AUDIT)
pra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pra)

PASSED = []
FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASSED.append(name)
        print(f"  PASS  {name}")
    else:
        FAILED.append((name, detail))
        print(f"  FAIL  {name}  {detail}")


def _mk_run_doc(prompt: str, response: str = "resp") -> str:
    """Build a cron run document in the real layout."""
    return (
        "# Cron Job: J\n\n"
        "**Job ID:** J\n"
        "**Run Time:** 2026-01-01 00:00:00\n"
        "**Schedule:** 0 0 * * *\n\n"
        "**Prompt Characters:** %d\n"
        "## Prompt\n\n"
        "%s\n\n"
        "**Response Characters:** %d\n"
        "## Response\n\n"
        "%s\n"
        % (len(prompt), prompt, len(response), response)
    )


# ---------------------------------------------------------------------------
# NC3 / NC4: extraction + normalisation unit checks
# ---------------------------------------------------------------------------
print("[NC3/NC4] prompt extraction boundary + volatile normalisation")
doc = _mk_run_doc("HELLO PROMPT", "SOME RESPONSE BODY\n---\nMORE RESPONSE")
extracted = pra._extract_run_prompt(doc)
check("NC3a extraction returns the prompt, not the response",
      extracted is not None and "HELLO PROMPT" in extracted and "RESPONSE BODY" not in extracted,
      f"got={extracted!r}")
check("NC3b a response-only change leaves the prompt hash unchanged",
      pra._sha(pra._normalise_prompt_volatile(extracted)) ==
      pra._sha(pra._normalise_prompt_volatile(pra._extract_run_prompt(
          _mk_run_doc("HELLO PROMPT", "COMPLETELY DIFFERENT RESPONSE\n---\nX")))))
doc2 = pra._extract_run_prompt(_mk_run_doc("HELLO PROMPT CHANGED", "SOME RESPONSE BODY"))
check("NC3c a prompt change DOES change the prompt hash",
      pra._sha(pra._normalise_prompt_volatile(extracted)) !=
      pra._sha(pra._normalise_prompt_volatile(doc2)))

t1 = pra._normalise_prompt_volatile("[CURRENT RUN TIME: Thursday, 2026-12-31 08:00 CST (UTC+08:00)]\nBODY")
t2 = pra._normalise_prompt_volatile("[CURRENT RUN TIME: Friday, 2026-12-31 16:00 CST (UTC+08:00)]\nBODY")
check("NC4a a different per-fire timestamp normalises to the same value", t1 == t2,
      f"{t1!r} != {t2!r}")
check("NC4b normalisation still detects a real prompt edit",
      pra._normalise_prompt_volatile("BODY A") != pra._normalise_prompt_volatile("BODY B"))

# ---------------------------------------------------------------------------
# Synthetic layouts
# ---------------------------------------------------------------------------


def build_layout(tmp: str, *, good: bool) -> dict:
    """Build a fake HOME with either a compliant (good) or violating (bad) layout."""
    home = os.path.join(tmp, "home")
    cron_out = os.path.join(home, ".hermes", "cron", "output", "J1")
    os.makedirs(cron_out, exist_ok=True)
    os.makedirs(os.path.join(home, ".hermes", "skills", "s"), exist_ok=True)

    soul = os.path.join(home, ".hermes", "SOUL.md")
    with open(soul, "w", encoding="utf-8") as f:
        f.write("# SOUL.md — test\n")

    jobs = os.path.join(home, ".hermes", "cron", "jobs.json")
    job = {"id": "J1", "name": "job", "prompt": "STABLE PROMPT"}
    with open(jobs, "w", encoding="utf-8") as f:
        json.dump({"jobs": [job]}, f)

    db = os.path.join(home, ".hermes", "state.db")
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE system_prompts(hash TEXT PRIMARY KEY, prompt TEXT)")
    c.execute("CREATE TABLE sessions(id TEXT, system_prompt_hash TEXT)")
    c.execute("INSERT INTO system_prompts VALUES ('h1','x')")
    c.execute("INSERT INTO sessions VALUES ('s1','h1')")
    c.commit()
    c.close()

    if good:
        # one stable prompt across two runs, a SKILL.md WITH frontmatter, a release pointer table,
        # a golden set, and a fresh backup
        for d in ("2026-01-01_00-00-00.md", "2026-01-02_00-00-00.md"):
            with open(os.path.join(cron_out, d), "w", encoding="utf-8") as f:
                f.write(_mk_run_doc("STABLE PROMPT"))
        with open(os.path.join(home, ".hermes", "skills", "s", "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: s\ndescription: d\n---\nbody\n")
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE prompt_releases(id TEXT PRIMARY KEY, version TEXT)")
        c.execute("INSERT INTO prompt_releases VALUES ('r1','v1')")
        c.commit()
        c.close()
        os.makedirs(os.path.join(home, ".hermes", "self-improvement"), exist_ok=True)
        with open(os.path.join(home, ".hermes", "self-improvement",
                               "prompt_golden_set.jsonl"), "w") as f:
            f.write("{}\n")
        # a config.yaml WITH backups, and a SOUL.md backup
        with open(os.path.join(home, ".hermes", "config.yaml"), "w") as f:
            f.write("model: x\n")
        with open(os.path.join(home, ".hermes", "config.yaml.bak_1"), "w") as f:
            f.write("model: y\n")
        with open(soul + ".bak_1", "w") as f:
            f.write("# SOUL.md — test old\n")
        # a fresh jobs.json backup
        with open(jobs + ".bak_1", "w") as f:
            f.write(json.dumps({"jobs": [job]}))
    else:
        # BAD: two different prompts across two runs, a SKILL.md WITHOUT frontmatter,
        # no release pointer, no golden set, no backups, and a stale jobs.json backup
        with open(os.path.join(cron_out, "2026-01-01_00-00-00.md"), "w", encoding="utf-8") as f:
            f.write(_mk_run_doc("PROMPT VERSION ONE"))
        with open(os.path.join(cron_out, "2026-01-02_00-00-00.md"), "w", encoding="utf-8") as f:
            f.write(_mk_run_doc("PROMPT VERSION TWO COMPLETELY DIFFERENT"))
        with open(os.path.join(home, ".hermes", "skills", "s", "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("# no frontmatter here\nbody\n")
        with open(os.path.join(home, ".hermes", "config.yaml"), "w") as f:
            f.write("model: x\n")
        with open(os.path.join(home, ".hermes", "config.yaml.bak_1"), "w") as f:
            f.write("model: y\n")
        # a STALE jobs.json backup (old mtime)
        stale = jobs + ".bak_stale"
        with open(stale, "w") as f:
            f.write(json.dumps({"jobs": [job]}))
        os.utime(stale, (1000000, 1000000))

    return {
        "jobs": jobs,
        "state_db": db,
        "home": home,
        "cron_output_root": os.path.join(home, ".hermes", "cron", "output"),
    }


def run_audit(layout: dict) -> set:
    """Run every rule against a layout, returning the set of fired rule ids."""
    ctx = pra.collect(type("A", (), {
        "state_db": layout["state_db"], "jobs": layout["jobs"]})())
    # point the collector at the synthetic HOME
    old_home, old_skill_dirs = pra.HOME, list(pra.SKILL_DIRS)
    pra.HOME = layout["home"]
    pra.SKILL_DIRS = [os.path.join(layout["home"], ".hermes", "skills")]
    try:
        ctx = pra.collect(type("A", (), {
            "state_db": layout["state_db"], "jobs": layout["jobs"]})())
        fired = set()
        for rid, sev, surface, title, fn in pra.RULES:
            try:
                if fn(ctx):
                    fired.add(rid)
            except Exception as exc:
                print(f"    rule {rid} raised {type(exc).__name__}: {exc}")
                raise
        return fired
    finally:
        pra.HOME, pra.SKILL_DIRS = old_home, old_skill_dirs


# ---------------------------------------------------------------------------
# NC1 / NC2: bad fires, good is silent
# ---------------------------------------------------------------------------
print("\n[NC1/NC2] synthetic layouts")
tmp = tempfile.mkdtemp(prefix="pr_neg_")
try:
    bad = run_audit(build_layout(os.path.join(tmp, "bad"), good=False))
    print(f"  bad layout fired: {sorted(bad)}")
    check("NC1a PR-04 fires on a job whose prompt changed between runs", "PR-04" in bad)
    check("NC1b PR-08 fires when no release pointer exists", "PR-08" in bad)
    check("NC1c PR-09 fires when no prompt golden set exists", "PR-09" in bad)
    check("NC1d PR-07 fires on a SKILL.md without frontmatter", "PR-07" in bad)

    good = run_audit(build_layout(os.path.join(tmp, "good"), good=True))
    print(f"  good layout fired: {sorted(good)}")
    for rid in ("PR-04", "PR-08", "PR-09", "PR-07"):
        check(f"NC2 {rid} is SILENT on the compliant layout", rid not in good,
              f"still fired in good layout")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ---------------------------------------------------------------------------
# NC5: a broken/absent state.db must not crash and must not fabricate findings
# ---------------------------------------------------------------------------
print("\n[NC5] degraded inputs")
tmp2 = tempfile.mkdtemp(prefix="pr_neg2_")
try:
    corrupt = os.path.join(tmp2, "corrupt.db")
    with open(corrupt, "wb") as f:
        f.write(b"this is not a sqlite database at all")
    ctx = pra.collect(type("A", (), {"state_db": corrupt, "jobs": os.path.join(tmp2, "nope.json")})())
    check("NC5a a corrupt state.db does not crash the collector", ctx["state_db"] is None,
          f"state_db={ctx['state_db']}")
    fired = set()
    for rid, sev, surface, title, fn in pra.RULES:
        try:
            if fn(ctx):
                fired.add(rid)
        except Exception as exc:
            check(f"NC5b rule {rid} survives a corrupt state.db", False, f"{type(exc).__name__}: {exc}")
    check("NC5b all rules survive a corrupt state.db", True)
    check("NC5c no P0 finding is fabricated without a state.db",
          not ({"PR-08"} & fired), f"fired={sorted(fired)}")
finally:
    shutil.rmtree(tmp2, ignore_errors=True)

# ---------------------------------------------------------------------------
print()
print(f"SUMMARY: {len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    for name, detail in FAILED:
        print(f"  FAILED: {name}  {detail}")
    sys.exit(1)
sys.exit(0)
