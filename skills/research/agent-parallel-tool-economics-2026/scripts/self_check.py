#!/usr/bin/env python3
"""Negative-case self-check for parallel_batch_analyzer.

The skill's own acceptance rule: running the analyzer against a REAL database
can never reveal the analyzer's own bugs. These three cases must pass:

  1. Empty database      -> a legal "0 rounds" result, not a crash, and not a
                            bogus "100% optimized" claim.
  2. Read-only batch     -> classified as fully parallel.
  3. Batch with terminal -> classified as serialised (barrier).

Exits non-zero if any case fails.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parallel_batch_analyzer as pba  # noqa: E402


def _make_db(path: str, rows: list[tuple]) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, "
        "tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL, "
        "token_count INTEGER, finish_reason TEXT, reasoning TEXT, "
        "reasoning_details TEXT, codex_reasoning_items TEXT, reasoning_content TEXT, "
        "codex_message_items TEXT, platform_message_id TEXT, observed INTEGER, "
        "effect_disposition TEXT, active INTEGER, compacted INTEGER, api_content TEXT, "
        "display_kind TEXT, display_metadata TEXT, _compressed_summary INTEGER, "
        "display_identity BLOB, display_order INTEGER, message_uid TEXT, "
        "absorbed_message_uids TEXT, tool_call_uids TEXT, tool_call_uid TEXT)"
    )
    con.executemany(
        "INSERT INTO messages (id, session_id, role, tool_calls, finish_reason, "
        "display_metadata) VALUES (?,?,?,?,?,?)",
        rows,
    )
    # session_model_usage is required by the cost section.
    con.execute(
        "CREATE TABLE session_model_usage ("
        "session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT, "
        "billing_mode TEXT, task TEXT, api_call_count INTEGER, input_tokens INTEGER, "
        "output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
        "reasoning_tokens INTEGER, estimated_cost_usd REAL, actual_cost_usd REAL, "
        "cost_status TEXT, cost_source TEXT, first_seen REAL, last_seen REAL)"
    )
    con.execute(
        "INSERT INTO session_model_usage (session_id, model, api_call_count, "
        "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) "
        "VALUES ('s1','m',4,100,50,10000,100)"
    )
    con.commit()
    con.close()


def _tc(name: str, args: str = "{}") -> str:
    return json.dumps([
        {"id": f"c_{name}", "type": "function",
         "function": {"name": name, "arguments": args}}
    ])


def case1_empty_db() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "empty.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                    "role TEXT, tool_calls TEXT, finish_reason TEXT, display_metadata TEXT)")
        con.execute("CREATE TABLE session_model_usage (session_id TEXT, api_call_count INTEGER, "
                    "input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, "
                    "cache_write_tokens INTEGER)")
        con.commit()
        con.close()
        res = pba.analyse(path)
        assert res["emitted"]["tool_call_rounds"] == 0, res["emitted"]
        assert res["emitted"]["parallel_round_share_pct"] == 0.0, res["emitted"]
        assert res["headroom"]["savable_rounds_pct"] == 0.0, res["headroom"]
        assert res["headroom"]["savable_rounds_upper_bound"] == 0, res["headroom"]
        # No division-by-zero and no "100% smaller" claim.
        assert res["emitted"]["mean_emitted_width"] == 0.0
        assert res["executed"]["call_concurrency_rate_pct"] == 0.0
    print("PASS case1: empty database -> legal zero result, no false optimization claim")


def case2_readonly_batch() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "ro.db")
        _make_db(path, [
            (1, "s1", "assistant", json.dumps([
                {"id": "a", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"/tmp/x"}'}},
                {"id": "b", "type": "function",
                 "function": {"name": "web_search", "arguments": '{"query":"x"}'}},
            ]), None, None),
        ])
        res = pba.analyse(path)
        assert res["emitted"]["parallel_rounds"] == 1, res["emitted"]
        assert res["executed"]["fully_parallel_rounds"] == 1, res["executed"]
        assert res["executed"]["calls_run_concurrently"] == 2, res["executed"]
        assert res["executed"]["fully_serialised_rounds"] == 0, res["executed"]
        assert res["executed"]["serialised_reasons"] == [], res["executed"]
    print("PASS case2: read-only batch (read_file + web_search) -> fully parallel, 2 concurrent")


def case3_terminal_barrier() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "term.db")
        _make_db(path, [
            (1, "s1", "assistant", json.dumps([
                {"id": "a", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"/tmp/x"}'}},
                {"id": "b", "type": "function",
                 "function": {"name": "terminal",
                              "arguments": '{"command":"cat /tmp/x"}'}},
            ]), None, None),
        ])
        res = pba.analyse(path)
        assert res["emitted"]["parallel_rounds"] == 1, res["emitted"]
        assert res["executed"]["fully_parallel_rounds"] == 0, res["executed"]
        assert res["executed"]["fully_serialised_rounds"] == 1, res["executed"]
        assert res["executed"]["calls_run_concurrently"] == 0, res["executed"]
        reasons = dict(res["executed"]["serialised_reasons"])
        assert reasons.get("not_parallel_safe") == 1, res["executed"]
        assert "terminal" in dict(res["executed"]["serialised_tools"]), res["executed"]
    print("PASS case3: batch containing terminal -> serialised (not_parallel_safe)")


def case4_malformed_args() -> None:
    """Unparseable arguments must be a barrier, never a crash."""
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "bad.db")
        _make_db(path, [
            (1, "s1", "assistant", json.dumps([
                {"id": "a", "type": "function",
                 "function": {"name": "read_file", "arguments": "NOT-JSON"}},
                {"id": "b", "type": "function",
                 "function": {"name": "web_search", "arguments": '{"query":"x"}'}},
            ]), None, None),
        ])
        res = pba.analyse(path)
        reasons = dict(res["executed"]["serialised_reasons"])
        assert reasons.get("unparseable_args") == 1, res["executed"]
    print("PASS case4: unparseable args -> barrier (unparseable_args), no crash")


def case5_missing_db() -> None:
    code = pba.main(["--db", "/nonexistent/path/xyz.db"])
    assert code == 1, code
    print("PASS case5: missing database -> exit code 1, no traceback")


if __name__ == "__main__":
    failures = []
    for fn in (case1_empty_db, case2_readonly_batch, case3_terminal_barrier,
               case4_malformed_args, case5_missing_db):
        try:
            fn()
        except AssertionError as exc:
            failures.append((fn.__name__, str(exc)))
            print(f"FAIL {fn.__name__}: {exc}")
    if failures:
        print(f"\n{len(failures)} case(s) FAILED")
        raise SystemExit(1)
    print("\nall 5 negative-case checks passed")
