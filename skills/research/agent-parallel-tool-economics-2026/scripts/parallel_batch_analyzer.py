#!/usr/bin/env python3
"""Measure parallel-tool-call (batching) behaviour and cost headroom in a Hermes state.db.

Read-only. Never writes to the database.

Why this exists
---------------
The research literature reports that parallel tool calling cuts round-trips,
latency and cost. But there are TWO different numbers and they are not the
same thing:

  * EMITTED width  — how many tool calls the MODEL put in one assistant turn.
  * EXECUTED width — how many of those calls Hermes actually ran CONCURRENTLY.

Hermes' batch planner (``agent/tool_dispatch_helpers.py::_plan_tool_batch_segments``)
splits an emitted batch into ordered parallel/sequential segments. A call that
is not parallel-safe, or whose arguments are unparseable, or that overlaps a
writer's path reservation, becomes a BARRIER: it serialises and splits the
run. So an emitted batch of 3 may execute as 2 parallel + 1 sequential.

Reporting emitted width alone would overstate the saving. This script reports
both, and prices the headroom using the session's own mean cache-read per API
call (each avoided round-trip avoids one full context re-read).

The local-specific risk that the papers do not cover is also measured: a
parallel round makes a lost/interrupted turn ineligible for answer-only
recovery (``session_rules/safe_continuation.py`` -> ``PARALLEL_TOOL_ROUND``),
because the safety rule requires every tool round to have been serial.

Usage
-----
    python3 parallel_batch_analyzer.py [--db PATH] [--json] [--min-batch 2]

Exit codes
----------
    0  ran successfully (an empty database is a valid, boring result)
    1  database missing / unreadable
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from typing import Any

# --- Mirrors agent/tool_dispatch_helpers.py ------------------------------
# Interactive / user-facing tools never run concurrently: any of these in a
# batch is a barrier.
NEVER_PARALLEL_TOOLS = frozenset({
    "clarify", "manage_connections", "manage_catalog", "setup_beat", "set_theme",
})

# Read-only tools with no shared mutable session state.
PARALLEL_SAFE_TOOLS = frozenset({
    "connectors__execute",
    "image_generate",
    "read_file",
    "search_files",
    "session_search",
    "skill_view",
    "skills_list",
    "vision_analyze",
    "web_extract",
    "web_search",
})

# Filesystem tools admitted by path overlap (readers share a subtree, writers
# conflict with ANY overlapping reservation).
PATH_SCOPED_READERS = frozenset({"read_file", "search_files"})
PATH_SCOPED_WRITERS = frozenset({"write_file", "patch"})

# Tools that can NEVER be parallel-safe in Hermes: they are not in
# _PARALLEL_SAFE_TOOLS, not path-scoped, and not MCP servers that opted in.
# ``terminal`` and ``execute_code`` fall here unless a registry entry extends
# their deadline (which would make them extended-deadline barriers instead).
KNOWN_SEQUENTIAL_BY_DEFAULT = frozenset({
    "terminal", "execute_code", "browser_exec", "delegate_task",
    "write_file", "patch", "task_complete", "memory",
})

DEFAULT_DB = os.path.expanduser("~/.hermes/state.db")


# ---------------------------------------------------------------- helpers


def _call_name(tc: Any) -> str:
    """Extract the tool name from a tool_call entry, tolerating shape drift."""
    if not isinstance(tc, dict):
        return "<malformed>"
    fn = tc.get("function")
    if isinstance(fn, dict):
        name = fn.get("name")
        if isinstance(name, str) and name:
            return name
    for key in ("name", "tool_name"):
        val = tc.get(key)
        if isinstance(val, str) and val:
            return val
    return "<unknown>"


def _call_args(tc: Any) -> Any:
    if not isinstance(tc, dict):
        return None
    fn = tc.get("function")
    if isinstance(fn, dict):
        raw = fn.get("arguments")
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except Exception:
                return None
        return raw
    return None


def _parse_tool_calls(raw: Any) -> list[Any]:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8", "replace")
        except Exception:
            return []
    if not isinstance(raw, str):
        return []
    s = raw.strip()
    if not s or s == "[]":
        return []
    try:
        parsed = json.loads(s)
    except Exception:
        return []
    return parsed if isinstance(parsed, list) else []


def _is_interrupted(row: sqlite3.Row) -> bool:
    """Mirror agent/message_sanitization.close_interrupted_tool_sequence."""
    if (row["finish_reason"] or "") == "interrupted":
        return True
    meta = row["display_metadata"]
    if isinstance(meta, str) and meta.strip():
        try:
            meta = json.loads(meta)
        except Exception:
            return False
    if isinstance(meta, dict) and meta.get("interrupted") is True:
        return True
    return False


def _admit(name: str, args: Any) -> tuple[bool, str]:
    """Classify one call the way the Hermes batch planner would.

    Returns ``(parallel_safe, reason)``. This is a STATIC approximation of
    ``_classify_batch_admission``: it does not resolve MCP server opt-in or
    per-tool extended deadlines (both need the live registry), so the
    approximation errs toward "sequential" for those.
    """
    if name in NEVER_PARALLEL_TOOLS:
        return False, "interactive_barrier"
    if not isinstance(args, dict):
        return False, "unparseable_args"
    if name in PATH_SCOPED_READERS or name in PATH_SCOPED_WRITERS:
        return True, "path_scoped"
    if name in PARALLEL_SAFE_TOOLS:
        return True, "parallel_safe"
    if name.startswith("mcp__"):
        return False, "server_opt_out_or_unknown"
    if name in KNOWN_SEQUENTIAL_BY_DEFAULT:
        return False, "not_parallel_safe"
    return False, "not_parallel_safe"


def _plan_segments(calls: list[Any]) -> tuple[list[list[int]], list[dict[str, Any]]]:
    """Split an emitted batch into parallel runs, mirroring the planner's shape.

    Returns ``(runs, serialised)`` where ``runs`` is a list of lists of call
    indices that CAN run concurrently, and ``serialised`` lists the calls that
    became a barrier (with the reason). A run of one call is demoted to
    sequential by the real planner ("singleton_run").
    """
    admissions = []
    for c in calls:
        name = _call_name(c)
        ok, reason = _admit(name, _call_args(c))
        admissions.append((name, ok, reason))

    runs: list[list[int]] = []
    serialised: list[dict[str, Any]] = []
    current: list[int] = []
    for i, (name, ok, reason) in enumerate(admissions):
        if not ok:
            serialised.append({"index": i, "name": name, "reason": reason})
            if current:
                runs.append(current)
                current = []
            continue
        current.append(i)
    if current:
        runs.append(current)
    return runs, serialised


# ---------------------------------------------------------------- analysis


def analyse(db_path: str, min_batch: int = 2) -> dict[str, Any]:
    if not os.path.exists(db_path):
        raise FileNotFoundError(db_path)

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    rows = con.execute(
        "SELECT id, session_id, role, tool_calls, finish_reason, display_metadata "
        "FROM messages WHERE role IN ('assistant','tool') ORDER BY id"
    ).fetchall()

    by_session: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_session[r["session_id"]].append(r)

    total_rounds = 0
    single_rounds = 0
    parallel_emitted = 0
    width_hist: Counter[int] = Counter()
    tool_counts: Counter[str] = Counter()
    parallel_tool_counts: Counter[str] = Counter()
    serialised_reasons: Counter[str] = Counter()
    serialised_tools: Counter[str] = Counter()
    exec_width_hist: Counter[int] = Counter()
    fully_parallel_rounds = 0
    partially_parallel_rounds = 0
    fully_serialised_rounds = 0
    executed_parallel_calls = 0
    total_calls = 0
    interrupted_rounds = 0
    interrupted_parallel = 0

    per_session_rounds: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for session_id, srows in by_session.items():
        for r in srows:
            if r["role"] != "assistant":
                continue
            calls = _parse_tool_calls(r["tool_calls"])
            if not calls:
                continue
            total_rounds += 1
            names = [_call_name(c) for c in calls]
            width = len(calls)
            width_hist[width] += 1
            tool_counts.update(names)
            total_calls += width
            interrupted = _is_interrupted(r)
            if interrupted:
                interrupted_rounds += 1
            if width >= min_batch:
                parallel_emitted += 1
                parallel_tool_counts.update(names)
                if interrupted:
                    interrupted_parallel += 1
            else:
                single_rounds += 1

            runs, serialised = _plan_segments(calls)
            parallel_runs = [run for run in runs if len(run) >= 2]
            n_exec_parallel = sum(len(run) for run in parallel_runs)
            exec_width_hist[min(n_exec_parallel, 6)] += 1
            executed_parallel_calls += n_exec_parallel
            if n_exec_parallel == width:
                fully_parallel_rounds += 1
            elif n_exec_parallel == 0:
                fully_serialised_rounds += 1
            else:
                partially_parallel_rounds += 1
            for s in serialised:
                serialised_reasons[s["reason"]] += 1
                serialised_tools[s["name"]] += 1

            per_session_rounds[session_id].append(
                {
                    "id": r["id"],
                    "width": width,
                    "names": names,
                    "n_exec_parallel": n_exec_parallel,
                    "runs": parallel_runs,
                    "calls": calls,
                }
            )

    # ---- headroom: how many rounds could be avoided ----------------------
    # Only READ-ONLY rounds are safely batchable. A round that contains a
    # writer or a non-parallel-safe tool can never merge with a neighbour.
    savable_rounds = 0
    rounds_measured = 0
    sessions_with_headroom = 0
    for session_id, s_rounds in per_session_rounds.items():
        rounds_measured += len(s_rounds)
        groups = 0
        in_group = False
        for x in s_rounds:
            readonly = all(
                _admit(n, _call_args(c))[0]
                for n, c in zip(x["names"], x["calls"])
            )
            if readonly:
                if not in_group:
                    groups += 1
                    in_group = True
            else:
                in_group = False
        saved = len(s_rounds) - groups
        if saved > 0:
            sessions_with_headroom += 1
            savable_rounds += saved

    # ---- cost of the headroom --------------------------------------------
    usage_rows: list[sqlite3.Row] = []
    try:
        usage_rows = con.execute(
            "SELECT session_id, SUM(api_call_count) AS api_calls, "
            "       SUM(cache_read_tokens) AS cache_read_tokens, "
            "       SUM(cache_write_tokens) AS cache_write_tokens, "
            "       SUM(input_tokens) AS input_tokens, "
            "       SUM(output_tokens) AS output_tokens "
            "FROM session_model_usage GROUP BY session_id"
        ).fetchall()
    except sqlite3.Error:
        # No usage table (fresh install / trimmed db): the headroom is still
        # reportable in rounds, just not priced in tokens.
        usage_rows = []
    usage = {r["session_id"]: r for r in usage_rows}

    saved_weighted = 0.0
    avoided_cache_read = 0.0
    api_calls_total = 0
    cache_read_total = 0
    for session_id, s_rounds in per_session_rounds.items():
        u = usage.get(session_id)
        if not u or not u["api_calls"]:
            continue
        api_calls_total += u["api_calls"]
        cache_read_total += (u["cache_read_tokens"] or 0)
        mean_cache_read = (u["cache_read_tokens"] or 0) / u["api_calls"]
        groups = 0
        in_group = False
        for x in s_rounds:
            readonly = all(
                _admit(n, _call_args(c))[0]
                for n, c in zip(x["names"], x["calls"])
            )
            if readonly:
                if not in_group:
                    groups += 1
                    in_group = True
            else:
                in_group = False
        saved = len(s_rounds) - groups
        if saved > 0:
            saved_weighted += saved
            avoided_cache_read += saved * mean_cache_read

    out: dict[str, Any] = {"db": db_path}
    out["emitted"] = {
        "tool_call_rounds": total_rounds,
        "total_tool_calls": total_calls,
        "single_call_rounds": single_rounds,
        "parallel_rounds": parallel_emitted,
        "parallel_round_share_pct": round(100.0 * parallel_emitted / total_rounds, 2)
        if total_rounds else 0.0,
        "mean_emitted_width": round(total_calls / total_rounds, 3) if total_rounds else 0.0,
        "max_emitted_width": max(width_hist) if width_hist else 0,
        "width_histogram": dict(sorted(width_hist.items())),
    }
    out["executed"] = {
        "fully_parallel_rounds": fully_parallel_rounds,
        "partially_parallel_rounds": partially_parallel_rounds,
        "fully_serialised_rounds": fully_serialised_rounds,
        "calls_run_concurrently": executed_parallel_calls,
        "call_concurrency_rate_pct": round(
            100.0 * executed_parallel_calls / total_calls, 2
        ) if total_calls else 0.0,
        "parallel_run_width_histogram": dict(sorted(exec_width_hist.items())),
        "serialised_reasons": serialised_reasons.most_common(),
        "serialised_tools": serialised_tools.most_common(15),
    }
    out["tools"] = {
        "top_tools": tool_counts.most_common(15),
        "tools_in_parallel_batches": parallel_tool_counts.most_common(15),
    }
    out["interruption"] = {
        "interrupted_rounds_total": interrupted_rounds,
        "interrupted_parallel_rounds": interrupted_parallel,
        "note": (
            "A parallel round makes a lost turn ineligible for answer-only "
            "recovery in Hermes (safe_continuation.PARALLEL_TOOL_ROUND): the "
            "safety rule requires every stored tool round to have been serial."
        ),
    }
    out["headroom"] = {
        "rounds_measured": rounds_measured,
        "sessions_with_headroom": sessions_with_headroom,
        "savable_rounds_upper_bound": savable_rounds,
        "savable_rounds_pct": round(100.0 * savable_rounds / rounds_measured, 2)
        if rounds_measured else 0.0,
        "saved_rounds_weighted_by_usage": round(saved_weighted, 1),
        "avoided_cache_read_tokens": int(avoided_cache_read),
        "api_calls_total": api_calls_total,
        "cache_read_tokens_total": cache_read_total,
        "note": (
            "Upper bound over READ-ONLY rounds only: assumes every adjacent "
            "run of read-only rounds could be emitted as ONE parallel round. "
            "Real models batch far less, so this is a ceiling, not a forecast."
        ),
    }
    out["sizes"] = {"sessions": len(by_session), "messages_scanned": len(rows)}
    con.close()
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DEFAULT_DB, help="path to Hermes state.db")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--min-batch", type=int, default=2, help="width counting as parallel")
    args = ap.parse_args(argv)

    try:
        result = analyse(args.db, args.min_batch)
    except FileNotFoundError:
        print(f"ERROR: database not found: {args.db}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"ERROR: sqlite failure: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    e = result["emitted"]
    print("=" * 68)
    print("EMITTED WIDTH — what the MODEL asked for")
    print("=" * 68)
    print(f"  tool-call rounds      : {e['tool_call_rounds']}")
    print(f"  total tool calls     : {e['total_tool_calls']}")
    print(f"  single-call rounds   : {e['single_call_rounds']}")
    print(f"  parallel rounds      : {e['parallel_rounds']} "
          f"({e['parallel_round_share_pct']}% of rounds)")
    print(f"  mean emitted width   : {e['mean_emitted_width']}  "
          f"(max {e['max_emitted_width']})")
    print(f"  width histogram      : {e['width_histogram']}")

    x = result["executed"]
    print()
    print("=" * 68)
    print("EXECUTED WIDTH — what HERMES actually ran concurrently")
    print("=" * 68)
    print(f"  fully parallel rounds   : {x['fully_parallel_rounds']}")
    print(f"  partially parallel      : {x['partially_parallel_rounds']}")
    print(f"  fully serialised        : {x['fully_serialised_rounds']}")
    print(f"  calls run concurrently  : {x['calls_run_concurrently']}")
    print(f"  call concurrency rate   : {x['call_concurrency_rate_pct']}%")
    print(f"  parallel run widths     : {x['parallel_run_width_histogram']}")
    print(f"  serialised reasons      : {x['serialised_reasons']}")
    print(f"  serialised tools (top)  : {x['serialised_tools'][:10]}")

    i = result["interruption"]
    print()
    print("=" * 68)
    print("INTERRUPTION ATTRIBUTION (the local price of batching)")
    print("=" * 68)
    print(f"  interrupted rounds total   : {i['interrupted_rounds_total']}")
    print(f"    of which parallel rounds : {i['interrupted_parallel_rounds']}")
    print(f"  note: {i['note']}")

    h = result["headroom"]
    print()
    print("=" * 68)
    print("ROUND-TRIP HEADROOM (ceiling, read-only rounds only)")
    print("=" * 68)
    print(f"  rounds measured            : {h['rounds_measured']}")
    print(f"  sessions with headroom     : {h['sessions_with_headroom']}")
    print(f"  savable rounds (ceiling)   : {h['savable_rounds_upper_bound']} "
          f"({h['savable_rounds_pct']}%)")
    print(f"  avoided cache-read tokens  : {h['avoided_cache_read_tokens']:,}")
    print(f"  api calls (sessions w/ usg): {h['api_calls_total']:,}")
    print(f"  cache-read tokens total    : {h['cache_read_tokens_total']:,}")
    print(f"  note: {h['note']}")

    s = result["sizes"]
    print()
    print(f"scanned {s['messages_scanned']} messages across {s['sessions']} sessions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
