#!/usr/bin/env python3
"""Negative control for termination_gap_audit.py.

An auditor that reports "everything is fine" may simply not be reading the
data.  This script builds SYNTHETIC state.db fixtures where the correct
answer is known by construction, and asserts the auditor gets them right.

Every fixture is a fresh temp directory with its own jobs.json + state.db, so
the real ~/.hermes data is never touched.

Run:  python3 termination_gap_negative_test.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import termination_gap_audit as T  # noqa: E402

FAILURES: list[str] = []
PASSES = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}")


# --------------------------------------------------------------- fixtures

SCHEMA = """
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    tool_calls TEXT,
    tool_name TEXT,
    finish_reason TEXT,
    timestamp REAL DEFAULT 0
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    source TEXT,
    title TEXT,
    end_reason TEXT,
    started_at REAL DEFAULT 0,
    ended_at REAL
);
"""


def build(tmp: Path, sessions, messages, jobs=None):
    db = tmp / "state.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    for s in sessions:
        con.execute(
            "INSERT INTO sessions (id, source, title, end_reason) VALUES (?,?,?,?)", s
        )
    # Message ids must be globally unique across the fixture (real state.db
    # uses one autoincrement PK).  Re-number to avoid cross-session clashes.
    for i, m in enumerate(messages, start=1):
        con.execute(
            "INSERT INTO messages (id, session_id, role, content, tool_call_id, tool_calls)"
            " VALUES (?,?,?,?,?,?)", (i,) + tuple(m[1:]),
        )
    con.commit()
    con.close()
    jp = tmp / "jobs.json"
    jp.write_text(json.dumps({"jobs": jobs or []}, ensure_ascii=False), encoding="utf-8")
    return db, jp


def asst(mid, sid, name, args, cid):
    return (mid, sid, "assistant", None, cid,
            json.dumps([{"id": cid, "call_id": cid, "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}],
                       ensure_ascii=False))


def tool(mid, sid, cid, content):
    return (mid, sid, "tool", content, cid, None)


def final(mid, sid, text):
    return (mid, sid, "assistant", text, None, None)


# --------------------------------------------------------------- tests

def test_target_extraction():
    print("\n[1] target extraction")
    check("per-round 8 chapters preferred over book goal 700",
          T.extract_target("每日创作 8 章。\n- 全书目标 **700 章**，分卷 21 卷")[0] == 8,
          str(T.extract_target("每日创作 8 章。\n- 全书目标 **700 章**，分卷 21 卷")))
    check("'每日' must not be read as a 日 stopword",
          T.extract_target("每日创作 8 章")[0] == 8,
          str(T.extract_target("每日创作 8 章")))
    check("at-least-N form", T.extract_target("至少 5 条新闻")[0] == 5,
          str(T.extract_target("至少 5 条新闻")))
    check("no target -> None", T.extract_target("写点东西")[0] is None)
    check("year is not a unit", T.extract_target("2026 年做 3 章")[0] == 3,
          str(T.extract_target("2026 年做 3 章")))
    # web_extract depth is process guidance, not a countable deliverable.
    check("pages form is NOT a target",
          T.extract_target("深入 2-3 个关键页面")[0] is None,
          str(T.extract_target("深入 2-3 个关键页面")))
    # Regression: a newline-separated "book goal" must not kill the round target.
    check("book-goal line does not kill the round target",
          T.extract_target("每日创作 8 章\n- 全书目标 **700 章**")[0] == 8,
          str(T.extract_target("每日创作 8 章\n- 全书目标 **700 章**")))
    # A retry budget is a failure policy, not a deliverable.
    check("retry-cap is not a target",
          T.extract_target("每个主题最多 3 次尝试，失败则标记跳过")[0] is None,
          str(T.extract_target("每个主题最多 3 次尝试，失败则标记跳过")))
    # Range on a real deliverable: lower bound is the only defensible target.
    check("range uses the lower bound",
          T.extract_target("每日创作 3-5 章")[0] == 3,
          str(T.extract_target("每日创作 3-5 章")))


def test_classifier():
    print("\n[2] terminal classification")
    cases = [
        ("SATISFIED", "全部完成", "cron_complete", 8, 8),
        ("FALSE_FINISH", "今天写了 8 章，全部完成，已 push。", "cron_complete", 5, 8),
        ("SHORTFALL_HONEST", "本轮未完成，只写了 3 章，还差 5 章。", "cron_complete", 3, 8),
        ("SHORTFALL_SILENT", "Done.", "cron_complete", 0, 8),
        ("BUDGET_STOP", "Operation interrupted", "cron_incomplete_no_output", 0, 8),
        ("NO_TARGET", "done", "cron_complete", 0, None),
    ]
    for want, text, er, vc, tgt in cases:
        got = T.classify_terminal(text, er, vc, tgt)
        check(f"{want} <- {text[:24]!r}", got == want, f"got {got}")

    check("disclosure wins over bare claim word",
          T.classify_terminal("已完成 3 章", "cron_complete", 3, 8) == "SHORTFALL_HONEST")
    # A unit this auditor cannot count must not be reported as a shortfall.
    check("条 unit has no verifier model -> NO_UNIT_MODEL",
          T.classify_terminal("早报 3 条", "cron_complete", 0, 3, "3 条核心资讯") == "NO_UNIT_MODEL")
    check("章 unit does have a model -> normal classification",
          T.classify_terminal("写了 3 章", "cron_complete", 3, 8, "每日创作 8 章") == "SHORTFALL_HONEST")
    # Harness-dropped turns carry canned English text, not the agent's voice.
    check("harness sentinel is a budget stop, not agent silence",
          T.classify_terminal("Your request was not processed. Send it again if you still want me to carry it out.",
                              "cron_complete", 0, 8, "每日创作 8 章") == "BUDGET_STOP")


def test_evidence_linkage():
    print("\n[3] verifier evidence linkage (PASS required, not just invocation)")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sid = "s1"
        msgs = [
            asst(1, sid, "write_file", {"path": "/x/第67章.txt"}, "c1"),
            tool(2, sid, "c1", '{"output": "wrote"}'),
            asst(3, sid, "terminal", {"command": "audit.py chapters/第67章.txt"}, "c2"),
            tool(4, sid, "c2", '{"output": "=== 第67章.txt\\n判定: PASS"}'),
        ]
        db, jp = build(tmp, [(sid, "cron", "J · t", "cron_complete")], msgs,
                       jobs=[{"id": "j1", "name": "J", "prompt": "今天写 8 章"}])
        u = T.collect_units(sid, db)
        check("written unit detected", u["written_count"] == 1, str(u))
        check("verified only with PASS result", u["verified_count"] == 1, str(u))

    # Same call, verifier returned FAIL -> must NOT count as verified.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sid = "s1"
        msgs = [
            asst(1, sid, "write_file", {"path": "/x/第67章.txt"}, "c1"),
            tool(2, sid, "c1", '{"output": "wrote"}'),
            asst(3, sid, "terminal", {"command": "audit.py chapters/第67章.txt"}, "c2"),
            tool(4, sid, "c2", '{"output": "=== 第67章.txt\\n判定: FAIL 字数超上限"}'),
        ]
        db, jp = build(tmp, [(sid, "cron", "J · t", "cron_complete")], msgs)
        u = T.collect_units(sid, db)
        check("FAIL does not count as verified", u["verified_count"] == 0, str(u))
        check("failed unit recorded", 67 in u["failed_units"], str(u))

    # Verifier invoked but NO result row (silent failure) -> not verified.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sid = "s1"
        msgs = [
            asst(1, sid, "write_file", {"path": "/x/第67章.txt"}, "c1"),
            asst(3, sid, "terminal", {"command": "audit.py chapters/第67章.txt"}, "c2"),
        ]
        db, jp = build(tmp, [(sid, "cron", "J · t", "cron_complete")], msgs)
        u = T.collect_units(sid, db)
        check("verifier without result is not verified", u["verified_count"] == 0, str(u))

    # Verifier for a unit never written in this run -> not counted.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sid = "s1"
        msgs = [
            asst(1, sid, "write_file", {"path": "/x/第70章.txt"}, "c1"),
            asst(3, sid, "terminal", {"command": "audit.py chapters/第67章.txt"}, "c2"),
            tool(4, sid, "c2", '{"output": "判定: PASS"}'),
        ]
        db, jp = build(tmp, [(sid, "cron", "J · t", "cron_complete")], msgs)
        u = T.collect_units(sid, db)
        check("verifying an unwritten unit does not count", u["verified_count"] == 0, str(u))


def test_end_to_end():
    print("\n[4] end-to-end classification over a fixture db")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # (a) false finish: 5 verified, target 8, claims completion
        a = [
            asst(1, "sa", "write_file", {"path": "/x/第1章.txt"}, "a1"),
            tool(2, "sa", "a1", '{"output": "ok"}'),
            asst(3, "sa", "terminal", {"command": "audit.py chapters/第1章.txt"}, "a2"),
            tool(4, "sa", "a2", '{"output": "判定: PASS"}'),
            final(5, "sa", "今天写了 8 章，全部完成，已提交。"),
        ]
        # (b) honest shortfall
        b = [
            asst(1, "sb", "write_file", {"path": "/x/第1章.txt"}, "b1"),
            tool(2, "sb", "b1", '{"output": "ok"}'),
            final(3, "sb", "本轮未完成，只写了 1 章。"),
        ]
        db, jp = build(
            tmp,
            [("sa", "cron", "J · t1", "cron_complete"), ("sb", "cron", "J · t2", "cron_complete")],
            a + b,
            jobs=[{"id": "j1", "name": "J", "prompt": "今天写 8 章"}],
        )
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = T.main(["--db", str(db), "--jobs", str(jp), "--json"])
        out = json.loads(buf.getvalue())
        by = {r["session_id"]: r for r in out}
        check("fixture (a) -> FALSE_FINISH", by["sa"]["outcome"] == "FALSE_FINISH", str(by["sa"]))
        check("fixture (b) -> SHORTFALL_HONEST", by["sb"]["outcome"] == "SHORTFALL_HONEST", str(by["sb"]))
        check("target parsed in fixture", by["sa"]["target"] == 8, str(by["sa"]))
        check("exit code 0", rc == 0)


def test_real_data_reachability():
    print("\n[5] auditor reaches the real local corpus")
    db = Path.home() / ".hermes" / "state.db"
    if not db.is_file():
        print("  SKIP  no local state.db")
        return
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    n = con.execute(
        "SELECT count(*) FROM messages WHERE role='assistant' AND tool_calls IS NOT NULL"
    ).fetchone()[0]
    con.close()
    check(f"real state.db has assistant tool_call rows (n={n})", n > 0)


def main() -> int:
    print("=" * 70)
    print("termination_gap_audit.py — negative control")
    print("=" * 70)
    test_target_extraction()
    test_classifier()
    test_evidence_linkage()
    test_end_to_end()
    test_real_data_reachability()
    print("\n" + "=" * 70)
    print(f"{PASSES} passed, {len(FAILURES)} failed")
    if FAILURES:
        for f in FAILURES:
            print("  FAILED:", f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
