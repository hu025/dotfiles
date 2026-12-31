#!/usr/bin/env python3
"""Negative controls for denominator_audit.py.

Two layers are required to trust an auditor:
  1. CONSTRUCTED counterexamples - prove the classification logic is right.
  2. MUTATED real data          - prove the real-data path actually reads it.

Only (1) proves the logic; only (2) proves the wiring. Both are here.

Run:  python3 denominator_audit_negative_test.py
Exit: 0 = all pass, 1 = at least one FAIL
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import denominator_audit as da  # noqa: E402

CST = timezone(timedelta(hours=8))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  -- {detail}" if detail and not cond else ""))


# ==========================================================================
# LAYER 1 - constructed counterexamples (logic)
# ==========================================================================
def layer1_constructed() -> None:
    print("\n[LAYER 1] constructed counterexamples")
    tmp = tempfile.mkdtemp(prefix="denom-neg-")
    try:
        # --- C1: prompt echo only -> must NOT be a real marker ---------------
        p = os.path.join(tmp, "echo.md")
        open(p, "w", encoding="utf-8").write(
            "## Prompt\n\n"
            "IMPORTANT: ... FAILURE: If a delegated child fails, put [CRON_FAILURE] "
            "on the first line by itself ...\n\n"
            "## Response\n\nAll good.\n"
        )
        c = da.classify_artifact(p)
        check("C1 prompt-echo is not a real marker", c["real_marker"] is False)
        check("C1 prompt-echo IS detected as echo", c["prompt_echo"] is True)

        # --- C2: real marker on its own line -> real marker -----------------
        p = os.path.join(tmp, "real.md")
        open(p, "w", encoding="utf-8").write(
            "## Prompt\n\n"
            "... put [CRON_FAILURE] on the first line by itself ...\n\n"
            "## Response\n\n"
            "[CRON_FAILURE]\n"
            "the child process died\n"
        )
        c = da.classify_artifact(p)
        check("C2 own-line marker IS a real marker", c["real_marker"] is True)
        check("C2 real marker is not also counted as echo", c["prompt_echo"] is False)

        # --- C3: marker NOT on its own line must not count ------------------
        p = os.path.join(tmp, "inline.md")
        open(p, "w", encoding="utf-8").write(
            "## Response\n\n[CRON_FAILURE] the child died mid-run\n"
        )
        c = da.classify_artifact(p)
        check("C3 inline marker (not own line) is not a real marker",
              c["real_marker"] is False)

        # --- C4: marker BEFORE the Response header is not a real marker ------
        # (the prompt echo block lives above the header)
        p = os.path.join(tmp, "before.md")
        open(p, "w", encoding="utf-8").write(
            "[CRON_FAILURE]\n\n## Response\n\ndone\n"
        )
        c = da.classify_artifact(p)
        check("C4 marker above the Response header is not real",
              c["real_marker"] is False)

        # --- C5: traceback / error text detection ---------------------------
        p = os.path.join(tmp, "tb.md")
        open(p, "w", encoding="utf-8").write(
            "## Response\n\nTraceback (most recent call last):\n"
            "  File \"x.py\", line 1\nValueError: boom\n"
        )
        c = da.classify_artifact(p)
        check("C5 traceback detected", c["traceback"] is True)
        check("C5 error text detected", c["error_text"] is True)

        # --- C6: cron expansion ---------------------------------------------
        # The window is half-open [start, end): a 1-day window excludes the end
        # instant, so a 6x/day schedule fires exactly 6 times.
        n = len(da.expand_cron("0 */4 * * *",
                               datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 2, tzinfo=CST)))
        check("C6 cron '0 */4 * * *' fires 6x/day", n == 6, f"got {n}")
        # every day 23:00 -> 1 per day
        n = len(da.expand_cron("0 23 * * *",
                               datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 2, tzinfo=CST)))
        check("C6 cron '0 23 * * *' fires 1x/day", n == 1, f"got {n}")
        # weekdays 09:30 -> 5 per week
        n = len(da.expand_cron("30 9 * * 1-5",
                               datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 8, tzinfo=CST)))
        check("C6 cron '30 9 * * 1-5' fires 5x/week", n == 5, f"got {n}")
        # every 15 min -> 96/day
        n = len(da.expand_cron("*/15 * * * *",
                               datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 2, tzinfo=CST)))
        check("C6 cron '*/15 * * * *' fires 96x/day", n == 96, f"got {n}")
        # the boundary instant must be EXCLUDED, not double counted
        n = len(da.expand_cron("0 0 * * *",
                               datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 2, tzinfo=CST)))
        check("C6 half-open window excludes the end instant", n == 1, f"got {n}")

        # --- C7: expected_runs for interval schedules -----------------------
        job = {"schedule": {"kind": "interval", "minutes": 120}}
        n = da.expected_runs(job, datetime(2026, 12, 1, tzinfo=CST),
                             datetime(2026, 12, 2, tzinfo=CST))
        check("C7 interval 120min over 24h = 12", n == 12, f"got {n}")

        # --- C8: empty / malformed inputs must not crash --------------------
        for expr in ("", "not a cron", "* * *", "* * * * * *"):
            try:
                da.expand_cron(expr, datetime(2026, 12, 1, tzinfo=CST),
                               datetime(2026, 12, 2, tzinfo=CST))
                ok = True
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(f"       expr={expr!r} raised {exc!r}")
        check("C8 malformed cron expressions do not crash", ok)

        # --- C9: classify on a nonexistent file ----------------------------
        c = da.classify_artifact(os.path.join(tmp, "does-not-exist.md"))
        check("C9 missing file degrades to all-false", c["real_marker"] is False
              and c["prompt_echo"] is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ==========================================================================
# LAYER 2 - mutated real data (wiring)
# ==========================================================================
def _build_fixture(root: str) -> None:
    """Build a miniature but structurally faithful hermes home."""
    cron_dir = os.path.join(root, "cron")
    out_dir = os.path.join(cron_dir, "output", "jobA")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(os.path.join(root, "cron"), exist_ok=True)

    # two artifacts: one real failure, one prompt echo
    with open(os.path.join(out_dir, "2026-12-01_00-00-00.md"), "w", encoding="utf-8") as f:
        f.write("## Prompt\n\nput [CRON_FAILURE] on the first line by itself\n\n"
                "## Response\n\n[CRON_FAILURE]\nboom\n")
    with open(os.path.join(out_dir, "2026-12-02_00-00-00.md"), "w", encoding="utf-8") as f:
        f.write("## Prompt\n\nput [CRON_FAILURE] on the first line by itself\n\n"
                "## Response\n\nfine\n")

    con = sqlite3.connect(os.path.join(cron_dir, "executions.db"))
    con.execute("CREATE TABLE executions (id TEXT PRIMARY KEY, job_id TEXT NOT NULL,"
                " status TEXT NOT NULL, claimed_at TEXT NOT NULL, finished_at TEXT)")
    con.execute("CREATE TABLE cron_incidents (id TEXT PRIMARY KEY, job_id TEXT NOT NULL,"
                " error_sig TEXT NOT NULL, state TEXT NOT NULL, failure_type TEXT,"
                " first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, acked_at TEXT,"
                " alerted_at TEXT, closed_at TEXT, error TEXT NOT NULL, output_file TEXT)")
    con.execute("INSERT INTO executions VALUES ('e1','jobA','completed','2026-12-01T00:00:00','2026-12-01T00:01:00')")
    con.execute("INSERT INTO cron_incidents VALUES ('i1','jobA','sig1','resolved','unknown',"
                "'2026-12-01T00:00:00','2026-12-01T00:00:00',NULL,NULL,NULL,'boom',NULL)")
    con.commit()
    con.close()

    jobs = [{"id": "jobA", "name": "jobA", "enabled": True,
             "schedule": {"kind": "cron", "expr": "0 * * * *"}}]
    with open(os.path.join(cron_dir, "jobs.json"), "w", encoding="utf-8") as f:
        json.dump(jobs, f)


def layer2_mutated_real() -> None:
    print("\n[LAYER 2] mutated real data (fixture)")
    tmp = tempfile.mkdtemp(prefix="denom-mut-")
    try:
        _build_fixture(tmp)
        now = datetime(2026, 12, 3, tzinfo=CST)

        base = da.run_audit(home=tmp, window_days=45, now=now)
        row = base["rows"][0]
        check("M1 fixture: real marker found", row["real_marker_count"] == 1,
              f"got {row['real_marker_count']}")
        # naive = artifacts that MENTION the literal at all. Both fixtures
        # contain the prompt template text, so naive=2 and the false-positive
        # rate is 0.5 - which is exactly the point: a naive grep flags both.
        check("M1 fixture: naive count = 2 (both files mention the literal)",
              row["naive_marker_count"] == 2, f"got {row['naive_marker_count']}")
        check("M1 fixture: false positive rate is 0.5",
              row["marker_false_positive_rate"] == 0.5,
              f"got {row['marker_false_positive_rate']}")
        check("M1 fixture: expected runs computed", row["D_expected"] > 0,
              f"got {row['D_expected']}")
        check("M1 fixture: observed runs counted", row["D_observed"] == 1,
              f"got {row['D_observed']}")

        # --- M2: MUTATION - remove the real marker from the artifact --------
        art = os.path.join(tmp, "cron", "output", "jobA", "2026-12-01_00-00-00.md")
        txt = open(art, encoding="utf-8").read()
        open(art, "w", encoding="utf-8").write(txt.replace("\n[CRON_FAILURE]\n", "\n"))
        mut = da.run_audit(home=tmp, window_days=45, now=now)
        mrow = mut["rows"][0]
        check("M2 mutation: removing the marker drops real count to 0",
              mrow["real_marker_count"] == 0, f"got {mrow['real_marker_count']}")
        check("M2 mutation: differs from baseline",
              mrow["real_marker_count"] != row["real_marker_count"])

        # --- M3: restore, then MUTATE the ledger (delete the incident) -----
        open(art, "w", encoding="utf-8").write(txt)
        con = sqlite3.connect(os.path.join(tmp, "cron", "executions.db"))
        con.execute("UPDATE cron_incidents SET first_seen_at='2020-01-01T00:00:00'")
        con.commit()
        con.close()
        mut2 = da.run_audit(home=tmp, window_days=45, now=now)
        m2 = mut2["rows"][0]
        check("M3 mutation: ageing the incident flips evidence_pruned",
              m2["evidence_pruned"] is True, f"got {m2['evidence_pruned']}")
        check("M3 mutation: baseline was not pruned", row["evidence_pruned"] is False)

        # --- M4: MUTATE the table name - must be detected, not silently empty
        con = sqlite3.connect(os.path.join(tmp, "cron", "executions.db"))
        con.execute("ALTER TABLE cron_incidents RENAME TO cron_incidents_x")
        con.commit()
        con.close()
        mut3 = da.run_audit(home=tmp, window_days=45, now=now)
        check("M4 mutation: renaming the incidents table is reported",
              mut3.get("ledger_error") is not None,
              f"ledger_error={mut3.get('ledger_error')!r}")
        check("M4 mutation: incident count drops to 0 (not silently retained)",
              mut3["totals"]["incidents"] == 0,
              f"got {mut3['totals']['incidents']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ==========================================================================
# LAYER 3 - invariants on the real installation
# ==========================================================================
def layer3_invariants() -> None:
    print("\n[LAYER 3] invariants on the real installation")
    try:
        res = da.run_audit(home=os.path.expanduser("~/.hermes"), window_days=45)
    except Exception as exc:  # noqa: BLE001
        check("I0 real audit runs without raising", False, repr(exc))
        return
    check("I0 real audit runs without raising", True)

    # I1: no two findings share (job_id, evidence)
    keys = [(f["job_id"], f["evidence"]) for f in res["findings"]]
    check("I1 no duplicate (job, evidence) findings",
          len(keys) == len(set(keys)),
          f"{len(keys)} findings, {len(set(keys))} unique")

    # I2: marker counts are internally consistent
    ok = all(r["naive_marker_count"] >= r["real_marker_count"] for r in res["rows"])
    check("I2 naive marker count >= real marker count for every job", ok)

    # I3: the false-positive rate equals the computed ratio
    ok = True
    for r in res["rows"]:
        n, real = r["naive_marker_count"], r["real_marker_count"]
        exp = round((n - real) / n, 4) if n else 0.0
        if abs(exp - r["marker_false_positive_rate"]) > 1e-6:
            ok = False
    check("I3 false-positive rate matches its own numerator/denominator", ok)

    # I4: retained artifacts MAY exceed the observed ledger rows - that is not
    # a bug, it is the ledger_evicted finding: a high-frequency job's traffic
    # evicts a low-frequency job's rows from the global 1000-row cap while the
    # job's own artifacts survive on disk. What must hold is that the
    # auditor REPORTS it rather than silently accepting it.
    evicted_rows = [r for r in res["rows"] if r["ledger_evicted"]]
    reported = {f["job_id"] for f in res["findings"] if f["kind"] == "ledger_evicted"}
    unreported = [r["name"] for r in evicted_rows if r["job_id"] not in reported]
    check("I4 every evicted job is reported as a finding", not unreported,
          str(unreported))
    check("I4 evicted count is consistent between rows and totals",
          res["totals"]["jobs_with_evicted_ledger_rows"] == len(evicted_rows),
          f"totals={res['totals']['jobs_with_evicted_ledger_rows']} rows={len(evicted_rows)}")

    # I5: the auditor must find the known real marker on this machine.
    # If this fails, the auditor is broken - it is the same class of bug that
    # made it report zero real failures.
    total_real = res["totals"]["total_real_markers"]
    check("I5 auditor detects the known real [CRON_FAILURE] artifacts",
          total_real > 0, f"total_real_markers={total_real}")

    # I6: D_expected >= D_observed always (the schedule is an upper bound on
    # what ran, modulo the retention window shrinking the ledger)
    bad = [r["name"] for r in res["rows"] if r["D_expected"] < r["D_observed"]]
    check("I6 expected runs >= observed runs for every job", not bad, str(bad))


def main() -> int:
    print("=" * 74)
    print("DENOMINATOR AUDIT - NEGATIVE CONTROLS")
    print("=" * 74)
    layer1_constructed()
    layer2_mutated_real()
    layer3_invariants()
    print("\n" + "=" * 74)
    print(f"PASS={len(PASS)}  FAIL={len(FAIL)}")
    if FAIL:
        for f in FAIL:
            print(f"  FAILED: {f}")
    print("=" * 74)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
