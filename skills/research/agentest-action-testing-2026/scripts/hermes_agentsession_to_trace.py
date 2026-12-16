#!/usr/bin/env python3
"""Extract a Hermes session from ~/.hermes/state.db into the JSON shape the
agentest Hermes adapter expects.

Usage:
    python3 hermes_agentsession_to_trace.py --session <session_id> [-o out.json]

The output is one record with a ``messages`` list. Feed it to agentest with:

    agentest std import --map hermes_map.json session.json -o session.otlp.json
    agentest std run --otlp session.otlp.json --format md

Reads the database read-only and never writes to it.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

STATE_DB = os.path.expanduser("~/.hermes/state.db")


def load_session(session_id: str, limit: int, db_path: str):
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        session = conn.execute(
            "SELECT id, source, model, title, started_at, ended_at, tool_call_count,"
            " message_count FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if session is None:
            raise SystemExit(f"session not found: {session_id}")
        rows = conn.execute(
            "SELECT id, role, content, tool_call_id, tool_calls, tool_name, timestamp"
            " FROM messages WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()

    messages = []
    for row in rows:
        if row["role"] not in ("user", "assistant", "tool"):
            continue
        messages.append(
            {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "tool_call_id": row["tool_call_id"],
                "tool_calls": row["tool_calls"],
                "tool_name": row["tool_name"],
                "timestamp": row["timestamp"],
            }
        )
        if limit and len(messages) >= limit:
            break

    return {
        "agent": "hermes",
        "session": dict(session),
        "messages": messages,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="Hermes session id")
    parser.add_argument("--limit", type=int, default=0, help="max messages (0 = all)")
    parser.add_argument("--db", default=STATE_DB)
    parser.add_argument("-o", "--out", default="-")
    args = parser.parse_args(argv)

    if not os.path.exists(args.db):
        print(f"state.db not found: {args.db}", file=sys.stderr)
        return 2

    record = load_session(args.session, args.limit, args.db)
    text = json.dumps(record, ensure_ascii=False, indent=1)
    if args.out == "-":
        sys.stdout.write(text)
    else:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"wrote {args.out} ({len(record['messages'])} messages)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
