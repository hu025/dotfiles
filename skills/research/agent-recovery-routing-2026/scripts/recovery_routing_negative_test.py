#!/usr/bin/env python3
"""Negative-control + mutation tests for recovery_routing_audit.py.

Two layers, both mandatory (see skill SKILL.md, "审计器写完必做双路验收"):

  LAYER 1 -- CONSTRUCTED COUNTEREXAMPLES (prove the classification logic)
    Synthetic traces with known failure kinds and known next-actions.
    Each must be classified exactly as expected.

  LAYER 2 -- MUTATED REAL DATA + KNOWN POSITIVES (prove the pipeline reads
    the real database at all)
    A classifier with a 0-finding output is indistinguishable from a
    classifier that never read the data. So:
      * mutate a real row so a known failure must be detected
      * re-run and require the mutated finding to appear
      * restore and require it to disappear
      * require KNOWN REAL POSITIVES (hand-verified rows from the live
        state.db) to be present in the baseline output

  Plus a general INVARIANT (worth more than any single bespoke assertion):
    no two events may share (session_id, message_id, action, next_tool).
    Duplicate evidence lines are the #1 way an audit inflates its own numbers.
"""
from __future__ import annotations

import collections
import copy
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import recovery_routing_audit as A  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append((name, detail))
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  -- {detail}" if detail and not cond else ""))


# ======================================================================
# LAYER 1: constructed counterexamples
# ======================================================================

def mk_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE messages (
        id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
        tool_name TEXT, tool_call_id TEXT, tool_calls TEXT)""")
    con.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def asst(sid, mid, calls):
    """assistant row carrying tool_calls: list of (call_id, name, args)."""
    tc = json.dumps([{"id": c, "call_id": c,
                      "function": {"name": n, "arguments": a}}
                     for c, n, a in calls])
    return (mid, sid, "assistant", "", None, None, tc)


def tool(sid, mid, call_id, payload, name=None):
    return (mid, sid, "tool", payload, name, call_id, None)


def build_case(sid, fail_payload, next_tool, next_args, first_args="{}"):
    """one failure -> one next tool call."""
    return [
        asst(sid, 1, [("c1", "terminal", first_args)]),
        tool(sid, 2, "c1", fail_payload),
        asst(sid, 3, [("c2", next_tool, next_args)]),
        tool(sid, 4, "c2", json.dumps({"exit_code": 0, "output": "ok"})),
    ]


def layer1():
    print("\n=== LAYER 1: constructed counterexamples ===")
    tmpd = tempfile.mkdtemp(prefix="rr_neg_")
    db = os.path.join(tmpd, "t.db")

    # --- failure kind classification ---
    cases = [
        ("transient timeout", json.dumps({"exit_code": 1, "output": "Command timed out after 60s"}), "TRANSIENT"),
        ("http 429", json.dumps({"exit_code": 1, "output": "HTTP 429 rate limit exceeded"}), "TRANSIENT"),
        ("connection reset", json.dumps({"exit_code": 1, "output": "ECONNRESET while reading"}), "TRANSIENT"),
        ("not found", json.dumps({"exit_code": 1, "output": "bash: command not found: foo"}), "DETERMINISTIC"),
        ("permission", json.dumps({"exit_code": 1, "output": "permission denied"}), "DETERMINISTIC"),
        ("module missing", json.dumps({"exit_code": 1, "output": "ModuleNotFoundError: No module named 'x'"}), "DETERMINISTIC"),
        ("interrupted", json.dumps({"exit_code": 1, "output": "Operation interrupted."}), "INTERRUPTED"),
        ("no signal", json.dumps({"exit_code": 1, "output": "something odd happened"}), "UNCLASSIFIED"),
    ]
    for label, payload, expect in cases:
        got = A.classify_failure_kind(A.parse_tool_result(payload)[1])
        check(f"kind[{label}] == {expect}", got == expect, f"got {got}")

    # --- BUG 3 regression: error text must come from output, not the envelope ---
    payload = json.dumps({"output": "bash: command not found: foo", "exit_code": 127})
    is_fail, err, ec = A.parse_tool_result(payload)
    check("BUG3: failure detected via exit_code", is_fail and ec == 127, f"{is_fail} {ec}")
    check("BUG3: error text is the output field", "command not found" in err, repr(err[:80]))
    check("BUG3: error text is NOT the json envelope", not err.lstrip().startswith("{"), repr(err[:40]))
    check("BUG3: classified DETERMINISTIC not UNCLASSIFIED",
          A.classify_failure_kind(err) == "DETERMINISTIC")

    # --- BUG 4 regression: exit_code_meaning is the only text available ---
    payload = json.dumps({"output": "", "exit_code": -15, "error": None,
                          "exit_code_meaning": "Command terminated by signal 15: SIGTERM"})
    is_fail, err, ec = A.parse_tool_result(payload)
    check("BUG4: exit_code_meaning is read when output/error are empty",
          is_fail and "SIGTERM" in err, repr(err[:80]))
    check("BUG4: signal kill classified INTERRUPTED",
          A.classify_failure_kind(err, ec) == "INTERRUPTED",
          A.classify_failure_kind(err, ec))

    # --- BUG 5 regression: explicitly benign outcomes are NOT failures ---
    for meaning in ("No matches found (not an error)",
                    "Files differ (expected, not an error)",
                    "Non-zero exit (often normal -- e.g. 'git diff' returns 1)"):
        payload = json.dumps({"output": "503", "exit_code": 1, "error": None,
                              "exit_code_meaning": meaning})
        is_fail, err, ec = A.parse_tool_result(payload)
        check(f"BUG5: '{meaning[:34]}...' is not a failure", not is_fail,
              f"is_fail={is_fail}")

    # --- BUG 6 regression: SIGTERM exit code alone -> INTERRUPTED ---
    check("BUG6: bare signal exit code classified INTERRUPTED",
          A.classify_failure_kind("", -15) == "INTERRUPTED")
    check("BUG6: bare SIGKILL exit code classified INTERRUPTED",
          A.classify_failure_kind("", -9) == "INTERRUPTED")
    check("BUG6: ordinary exit code with no text stays UNCLASSIFIED",
          A.classify_failure_kind("", 1) == "UNCLASSIFIED")

    # --- BUG 7 regression: background-process payload shape ---
    bg = {"session_id": "proc_x", "command": "pip install foo",
          "status": "exited", "pid": "123", "uptime_seconds": "15",
          "output_preview": "ERROR: could not find a version that satisfies foo",
          "exit_code": "1", "completion_reason": "exited", "termination_source": ""}
    is_fail, err, ec = A.parse_tool_result(json.dumps(bg))
    check("BUG7: background payload with string exit_code is a failure",
          is_fail and ec == 1, f"is_fail={is_fail} ec={ec!r}")
    check("BUG7: background payload text comes from output_preview",
          "could not find a version" in err, repr(err[:80]))
    check("BUG7: background payload classified DETERMINISTIC",
          A.classify_failure_kind(err, ec) == "DETERMINISTIC")
    bg_ok = dict(bg, exit_code="0")
    is_fail2, _, _ = A.parse_tool_result(json.dumps(bg_ok))
    check("BUG7: background payload with exit_code '0' is NOT a failure",
          not is_fail2)

    # --- BUG 2 regression: exact prev-call linkage with parallel calls ---
    tmpd2 = tempfile.mkdtemp(prefix="rr_neg2_")
    db2 = os.path.join(tmpd2, "t.db")
    rows = [
        asst("s1", 1, [("cA", "web_search", '{"q":"a"}'),
                       ("cB", "read_file", '{"path":"/b"}')]),
        tool("s1", 2, "cB", json.dumps({"exit_code": 1, "output": "no such file or directory"})),
        asst("s1", 3, [("cC", "web_extract", '{"urls":["x"]}')]),
        tool("s1", 4, "cC", json.dumps({"exit_code": 0, "output": "ok"})),
    ]
    mk_db(db2, rows)
    res = A.audit(db2)
    ev = [e for e in res["events"] if e["message_id"] == 2]
    check("BUG2: failed parallel call resolved", len(ev) == 1, str(ev))
    if ev:
        # prev tool must be read_file (the failing sibling), not web_search
        check("BUG2: exact prev linkage picks the RIGHT sibling",
              ev[0]["tool"] == "read_file", ev[0]["tool"])
    check("BUG2: prev_exact linkage used", res["prev_exact"] >= 1,
          f"exact={res['prev_exact']} approx={res['prev_approx']}")

    # --- BUG 1 regression: duplicate tool rows must not double-count ---
    tmpd3 = tempfile.mkdtemp(prefix="rr_neg3_")
    db3 = os.path.join(tmpd3, "t.db")
    rows = [
        asst("s1", 1, [("c1", "terminal", '{"command":"x"}')]),
        tool("s1", 2, "c1", json.dumps({"exit_code": 1, "output": "boom"})),
        tool("s1", 3, "c1", json.dumps({"exit_code": 1, "output": "boom"})),  # replay
        tool("s1", 4, "c1", json.dumps({"exit_code": 1, "output": "boom"})),  # replay
        asst("s1", 5, [("c2", "web_search", '{"q":"z"}')]),
        tool("s1", 6, "c2", json.dumps({"exit_code": 0, "output": "ok"})),
    ]
    mk_db(db3, rows)
    res = A.audit(db3)
    n_fail = sum(res["kind_counts"].values())
    check("BUG1: duplicate tool rows counted once", n_fail == 1, f"got {n_fail}")

    # --- routing action mapping ---
    mapping = [
        ("same tool same args -> RETRY", "terminal", '{"command":"x"}', "terminal", '{"command":"x"}', "RETRY"),
        ("same tool diff args -> TOOL_FIX", "terminal", '{"command":"x"}', "terminal", '{"command":"y"}', "TOOL_FIX"),
        ("read tool -> RETRIEVE_MORE", "terminal", '{"command":"x"}', "read_file", '{"path":"p"}', "RETRIEVE_MORE"),
        ("write tool -> LOCAL_REPAIR", "web_search", '{"q":"a"}', "write_file", '{"path":"p"}', "LOCAL_REPAIR"),
        ("other tool -> REPLAN", "web_search", '{"q":"a"}', "terminal", '{"command":"z"}', "REPLAN"),
    ]
    for label, pt, pa, nt, na, expect in mapping:
        got = A.classify_recovery(pt, pa, nt, na)
        check(f"action[{label}] == {expect}", got == expect, f"got {got}")

    # --- terminal failure population: no next tool call ---
    tmpd4 = tempfile.mkdtemp(prefix="rr_neg4_")
    db4 = os.path.join(tmpd4, "t.db")
    rows = [
        asst("s1", 1, [("c1", "terminal", '{"command":"x"}')]),
        tool("s1", 2, "c1", json.dumps({"exit_code": 1, "output": "boom"})),
        (3, "s1", "assistant", "here is the answer", None, None, None),
    ]
    mk_db(db4, rows)
    res = A.audit(db4)
    check("terminal: failure with no next call is not a routing decision",
          res["routing_decisions"] == 0 and res["terminal_failures"] == 1,
          f"rd={res['routing_decisions']} tf={res['terminal_failures']}")

    # --- [SILENT] termination ---
    tmpd5 = tempfile.mkdtemp(prefix="rr_neg5_")
    db5 = os.path.join(tmpd5, "t.db")
    rows = [
        asst("s1", 1, [("c1", "terminal", '{"command":"x"}')]),
        tool("s1", 2, "c1", json.dumps({"exit_code": 1, "output": "boom"})),
        (3, "s1", "assistant", "[SILENT]", None, None, None),
    ]
    mk_db(db5, rows)
    res = A.audit(db5)
    check("terminal: [SILENT] bucket",
          res["stop_counts"].get("STOPPED_SILENT") == 1, str(dict(res["stop_counts"])))

    # --- empty input must not crash and must not claim failures ---
    tmpd6 = tempfile.mkdtemp(prefix="rr_neg6_")
    db6 = os.path.join(tmpd6, "t.db")
    mk_db(db6, [])
    res = A.audit(db6)
    check("empty db: no failures, no crash",
          sum(res["kind_counts"].values()) == 0 and res["routing_decisions"] == 0)


# ======================================================================
# LAYER 2: mutation of REAL data + known positives
# ======================================================================

REAL_DB = os.path.expanduser("~/.hermes/state.db")


def layer2():
    print("\n=== LAYER 2: real-data mutation + known positives ===")
    if not os.path.exists(REAL_DB):
        check("real db present", False, REAL_DB)
        return

    tmpd = tempfile.mkdtemp(prefix="rr_mut_")
    mut = os.path.join(tmpd, "mut.db")

    # copy a SUBSET of the real db (keeps the test fast) into a separate file
    con = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    con.execute("ATTACH DATABASE ? AS mut", (mut,))
    con.execute("""CREATE TABLE mut.messages AS
                   SELECT id, session_id, role, content, tool_name, tool_call_id, tool_calls
                   FROM main.messages WHERE role IN ('assistant','tool','user')""")
    con.commit()
    con.close()

    # baseline on the mutated copy (must equal a run on the real db shape)
    base = A.audit(mut)
    base_total = sum(base["kind_counts"].values())
    check("baseline reads real rows", base_total > 100,
          f"total failures={base_total}")
    print(f"     baseline: {base_total} failures, "
          f"{base['routing_decisions']} routing, {base['terminal_failures']} terminal")

    # --- KNOWN POSITIVE: pick a real failure row and assert it is detected ---
    # The row must BOTH contain a deterministic-failure marker AND have a
    # non-zero exit_code -- a row whose exit_code is 0 is a success even if
    # its output happens to mention the phrase.
    # NOTE: json_extract() raises "malformed JSON" on non-JSON tool rows, so
    # the exit_code filter is applied in Python, not in SQL.
    # NOTE: "command not found" does not occur verbatim on this host; the
    # real deterministic failures are Python tracebacks / ModuleNotFoundError
    # / "Refusing to write" guards. So the marker list is the union.
    MARKERS = ("command not found", "ModuleNotFoundError", "Traceback",
               "Refusing to write", "unrecognized arguments",
               "Could not find a match")
    where = " OR ".join(f"content LIKE '%{m}%'" for m in MARKERS)
    con = sqlite3.connect(mut)
    cands = []
    for _id, _sid, _content in con.execute(
            f"""SELECT id, session_id, content FROM messages
                WHERE role='tool' AND ({where})"""):
        if len(cands) >= 5:
            break
        try:
            o = json.loads(_content)
        except Exception:
            continue
        ec = o.get("exit_code") if isinstance(o, dict) else None
        if isinstance(ec, int) and ec != 0:
            cands.append((_id, _sid, _content))
    con.close()
    real_fail = cands[0] if cands else None
    if real_fail:
        rid, rsid, rcontent = real_fail
        found = [e for e in base["events"] if e["message_id"] == rid]
        check("KNOWN POSITIVE: real 'command not found' row is detected",
              len(found) == 1, f"rid={rid} found={len(found)}")
        if found:
            check("KNOWN POSITIVE: classified DETERMINISTIC",
                  found[0]["kind"] == "DETERMINISTIC", found[0]["kind"])
    else:
        check("KNOWN POSITIVE: located a real deterministic-failure row", False,
              "no such row in db")

    # --- MUTATION: change a real SUCCESS row into a DETERMINISTIC failure ---
    con = sqlite3.connect(mut)
    cand = con.execute(
        """SELECT id, session_id FROM messages WHERE role='tool'
             AND content LIKE '{"exit_code": 0%' LIMIT 1""").fetchone()
    con.close()
    if cand:
        mid, msid = cand
        con = sqlite3.connect(mut)
        con.execute("UPDATE messages SET content=? WHERE id=?",
                    (json.dumps({"exit_code": 1, "output": "bash: command not found: zzz"}), mid))
        con.commit()
        con.close()
        mutated = A.audit(mut)
        mut_found = [e for e in mutated["events"] if e["message_id"] == mid]
        check("MUTATION: mutated row is detected as a failure",
              len(mut_found) == 1, f"found={len(mut_found)}")
        if mut_found:
            check("MUTATION: mutated row classified DETERMINISTIC",
                  mut_found[0]["kind"] == "DETERMINISTIC", mut_found[0]["kind"])
        # restore
        con = sqlite3.connect(mut)
        con.execute("UPDATE messages SET content=? WHERE id=?",
                    (json.dumps({"exit_code": 0, "output": "ok"}), mid))
        con.commit()
        con.close()
        restored = A.audit(mut)
        res_found = [e for e in restored["events"] if e["message_id"] == mid]
        check("MUTATION: restored row is no longer a failure",
              len(res_found) == 0, f"found={len(res_found)}")

    # --- GENERAL INVARIANT: no duplicate evidence lines ---
    seen = collections.Counter()
    for e in base["events"]:
        seen[(e["session_id"], e["message_id"], e["action"], e["next_tool"])] += 1
    dups = [k for k, v in seen.items() if v > 1]
    check("INVARIANT: no duplicate (session,msg,action,next) evidence lines",
          not dups, f"{len(dups)} dups e.g. {dups[:3]}")

    # --- GENERAL INVARIANT: every routing decision has a next tool ---
    bad = [e for e in base["events"]
           if e["action"] in A.ROUTED and e["next_tool"] is None]
    check("INVARIANT: routing decisions always name a next tool", not bad,
          f"{len(bad)} bad")

    # --- GENERAL INVARIANT: denominator adds up ---
    s = A.summarize(base)
    check("INVARIANT: routing + terminal + interrupted == total",
          s["routing_decisions"] + s["terminal_failures"]
          + s["excluded_interrupted"] == s["total_failures"],
          f"{s['routing_decisions']}+{s['terminal_failures']}+"
          f"{s['excluded_interrupted']} != {s['total_failures']}")
    check("INVARIANT: distribution percentages sum to ~100",
          abs(sum(s["distribution_pct"].values()) - 100) < 0.5,
          str(sum(s["distribution_pct"].values())))

    # --- GENERAL INVARIANT: dedup actually removed something ---
    con = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    raw = list(con.execute(
        "SELECT id, session_id, role, content, tool_name, tool_call_id, tool_calls "
        "FROM messages ORDER BY session_id, id"))
    con.close()
    deduped = A.dedupe_tool_rows(raw)
    removed = len(raw) - len(deduped)
    check("INVARIANT: dedup removed the known duplicates",
          removed == 2551, f"removed={removed} (expected 2551)")

    # --- GENERAL INVARIANT: classification is stable (determinism) ---
    a2 = A.audit(mut)
    check("INVARIANT: two runs on same data agree",
          a2["routing_decisions"] == base["routing_decisions"]
          and dict(a2["action_counts"]) == dict(base["action_counts"]))


def main():
    print("recovery_routing_audit negative controls")
    layer1()
    layer2()
    print(f"\n=== SUMMARY: {len(PASS)} PASS / {len(FAIL)} FAIL ===")
    for name, detail in FAIL:
        print(f"  FAIL: {name}  -- {detail}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
