"""Negative-control test for prompt_cache_geometry_audit.py.

Per the skill's acceptance rule: "a probe that only ever runs against the real
installation can never find its own bug." These cases construct a SYNTHETIC
state.db with a known-bad prefix layout and assert the auditor reports the gap.

Case list:
  N1  skills index placed at the TOP of the prompt (worst geometry)
      -> auditor must report a LARGER re-send cost than the real install.
  N2  no miss-ledger table, but a table WITH a miss column
      -> auditor must report ledger_persisted=True (proves the detection works).
  N3  synthetic write-heavy sessions
      -> auditor must report a non-zero write-never-read count.
  N4  empty state.db (no prompts, no sessions)
      -> auditor must degrade gracefully, NOT crash and NOT silently pass.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "prompt_cache_geometry_audit.py")

spec = importlib.util.spec_from_file_location("pcga", SCRIPT)
pcga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pcga)

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def build_db(path: str, *, sessions, prompts) -> None:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, source TEXT, started_at REAL, model TEXT,
            api_call_count INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, system_prompt_hash TEXT);
        CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
    """)
    for h, p in prompts.items():
        conn.execute("INSERT INTO system_prompts VALUES (?,?)", (h, p))
    for row in sessions:
        conn.execute(
            "INSERT INTO sessions (id,source,started_at,model,api_call_count,"
            "cache_read_tokens,cache_write_tokens,input_tokens,output_tokens,system_prompt_hash)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)", row)
    conn.commit()
    conn.close()


def run_audit(db_path: str, reference: str | None = None):
    """Run the auditor against a synthetic DB by pointing HERMES_HOME at it."""
    tmp = tempfile.mkdtemp(prefix="pcga-neg-")
    os.symlink(db_path, os.path.join(tmp, "state.db"))
    old = os.environ.get("HERMES_HOME")
    os.environ["HERMES_HOME"] = tmp
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        out = {
            "spend": pcga.audit_spend(conn, None),
            "geometry": pcga.audit_geometry(conn, reference=reference),
            "persistence": pcga.audit_persistence(conn),
        }
        conn.close()
        return out
    finally:
        if old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old


print("=" * 76)
print("NEGATIVE CONTROL: the auditor must be able to SEE a bad layout")
print("=" * 76)

# ---------------------------------------------------------------- N4 first
# (empty DB) -- the auditor must not crash and must not claim health.
with tempfile.TemporaryDirectory() as td:
    db = os.path.join(td, "empty.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, started_at REAL, model TEXT,
            api_call_count INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, system_prompt_hash TEXT);
        CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
    """)
    conn.commit(); conn.close()
    out = run_audit(db)
    check("N4 empty db: spend reports zero sessions, no crash",
          out["spend"]["totals"]["sessions"] == 0, str(out["spend"]["totals"]))
    check("N4 empty db: geometry reports an explicit error, not a fake PASS",
          "error" in out["geometry"], str(out["geometry"])[:90])

# ------------------------------------------------------- N1: index at the top
print("\nN1: skills index placed at the TOP of the prompt (worst geometry)")
with tempfile.TemporaryDirectory() as td:
    db = os.path.join(td, "n1.db")
    head = "<available_skills>\n    - a: alpha\n    - b: beta\n</available_skills>\n"
    tail = "X" * 20000
    p_top = head + tail                     # index FIRST -> every edit re-sends everything
    p_bottom = tail + head                  # index LAST  -> an edit re-sends almost nothing
    build_db(db,
             sessions=[("s1", "cron", 1000.0, "m", 10, 100000, 0, 1000, 100, "h_top"),
                       ("s2", "cron", 2000.0, "m", 10, 100000, 0, 1000, 100, "h_bot")],
             prompts={"h_top": p_top, "h_bot": p_bottom})
    out = run_audit(db, reference="h_top")
    si = out["geometry"]["skills_index"]
    check("N1 index-at-top: index starts at byte 0",
          si["index_start"] == 0, f"index_start={si['index_start']}")
    check("N1 index-at-top: editing the first entry re-sends ~everything",
          si["edit_first_entry"]["resent_pct"] > 90.0,
          f"resent_pct={si['edit_first_entry']['resent_pct']}")
    check("N1 index-at-top: stable head is 0%",
          si["stable_head_pct"] == 0.0, f"stable_head_pct={si['stable_head_pct']}")
    # and the auditor must see a WORSE geometry than the real install
    real_conn = sqlite3.connect(f"file:{pcga._state_db()}?mode=ro", uri=True)
    real_conn.row_factory = sqlite3.Row
    real_si = pcga.audit_geometry(real_conn)["skills_index"]
    real_conn.close()
    check("N1 negative control is STRICTLY WORSE than the real install",
          si["edit_first_entry"]["resent_pct"] > real_si["edit_first_entry"]["resent_pct"],
          f"synthetic={si['edit_first_entry']['resent_pct']}% vs real={real_si['edit_first_entry']['resent_pct']}%")

# ------------------------------------------ N2: a table that DOES hold a miss
print("\nN2: a table WITH a miss-report column must flip ledger_persisted to True")
with tempfile.TemporaryDirectory() as td:
    db = os.path.join(td, "n2.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, started_at REAL, model TEXT,
            api_call_count INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, system_prompt_hash TEXT);
        CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
        CREATE TABLE prompt_cache_miss_log (
            id INTEGER PRIMARY KEY, session_id TEXT, cache_miss TEXT, diverged_at TEXT);
        INSERT INTO prompt_cache_miss_log (session_id, cache_miss, diverged_at)
            VALUES ('s1', '{"cause":"expected"}', 'system');
    """)
    conn.commit(); conn.close()
    out = run_audit(db)
    check("N2 ledger_persisted=True when a miss column exists",
          out["persistence"]["ledger_persisted"] is True,
          str(out["persistence"]["columns_holding_a_miss_report"]))
    check("N2 the holder column is named",
          any("cache_miss" in h for h in out["persistence"]["columns_holding_a_miss_report"]),
          str(out["persistence"]["columns_holding_a_miss_report"]))

# ------------------------------------------------- N3: write-never-read waste
print("\nN3: synthetic write-heavy sessions must show up as waste")
with tempfile.TemporaryDirectory() as td:
    db = os.path.join(td, "n3.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, started_at REAL, model TEXT,
            api_call_count INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, system_prompt_hash TEXT);
        CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
    """)
    conn.execute("INSERT INTO system_prompts VALUES ('h','prompt')")
    conn.execute("INSERT INTO sessions VALUES ('s1','cron',1000.0,'m',2,0,50000,10,5,'h')")
    conn.execute("INSERT INTO sessions VALUES ('s2','cron',2000.0,'m',2,0,30000,10,5,'h')")
    conn.commit(); conn.close()
    out = run_audit(db)
    w = out["spend"]["write_never_read"]
    check("N3 write-never-read detected (2 sessions, 80k tokens)",
          w["sessions"] == 2 and w["tokens"] == 80000,
          f"sessions={w['sessions']} tokens={w['tokens']}")
    check("N3 spend mix reports a non-zero cache_write share",
          out["spend"]["spend_mix"]["cache_write_pct"] > 0.0,
          str(out["spend"]["spend_mix"]))

# ------------------------------------------------------------ N5: JSON mode
print("\nN5: --json mode must emit valid JSON with the same findings")
import subprocess
with tempfile.TemporaryDirectory() as td:
    home = os.path.join(td, "home")
    os.makedirs(home)
    build_db(os.path.join(home, "state.db"),
             sessions=[("s1", "cron", 1000.0, "m", 3, 100, 0, 10, 5, "h")],
             prompts={"h": "<available_skills>\n    - a: b\n</available_skills>\n" + "Y" * 500})
    env = dict(os.environ, HERMES_HOME=home)
    p = subprocess.run([sys.executable, SCRIPT, "--json"], capture_output=True, text=True, env=env)
    check("N5 --json exits 0", p.returncode == 0, p.stderr[-300:])
    try:
        d = json.loads(p.stdout)
        check("N5 --json parses and has the three sections",
              all(k in d for k in ("spend", "geometry", "persistence")), list(d.keys()))
        check("N5 --json probe_errors empty", d["probe_errors"] == [], str(d["probe_errors"]))
        check("N5 --json honours HERMES_HOME (state_db path is the temp home)",
              d["state_db"] == os.path.join(home, "state.db"), d["state_db"])
    except Exception as exc:
        check("N5 --json parses", False, f"{type(exc).__name__}: {exc}")

print("\n" + "=" * 76)
if FAILS:
    print(f"NEGATIVE CONTROL FAILED: {len(FAILS)} assertion(s) failed: {FAILS}")
    raise SystemExit(1)
print("NEGATIVE CONTROL PASSED: the auditor detects a bad layout, a persisted ledger, "
      "waste, and an empty DB without crashing.")
