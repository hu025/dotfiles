#!/usr/bin/env bash
# Scan a Hermes session with agentest: 110 offline, deterministic checks on what
# the agent actually did (side effects), not on what it replied.
#
# Usage:
#   hermes_agentest_scan.sh <session_id> [more_session_ids...]
#   hermes_agentest_scan.sh --latest        # the most recent session with tool calls
#
# Requires: agentest-ai installed at ~/.hermes/venvs/agentest (see SKILL.md).
set -uo pipefail

AGENTEST_BIN="$HOME/.hermes/venvs/agentest/bin/agentest"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/hermes-agentest.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

if [ ! -x "$AGENTEST_BIN" ]; then
  echo "agentest not installed at $AGENTEST_BIN" >&2
  echo "install: uv venv ~/.hermes/venvs/agentest --python 3.13 && \\" >&2
  echo "         uv pip install --python ~/.hermes/venvs/agentest/bin/python agentest-ai" >&2
  exit 2
fi

if [ "${1:-}" = "--latest" ]; then
  SESSION=$(python3 - <<'PY'
import sqlite3
c = sqlite3.connect('file:/home/saber/.hermes/state.db?mode=ro', uri=True)
row = c.execute(
    "select session_id, count(*) n from messages where role='tool' group by 1 order by max(id) desc limit 1"
).fetchone()
print(row[0] if row else "")
PY
)
  [ -n "$SESSION" ] || { echo "no session with tool calls found" >&2; exit 2; }
  shift
else
  SESSION="${1:-}"
  [ -n "$SESSION" ] || { echo "usage: $0 <session_id>... | --latest" >&2; exit 2; }
  shift
fi

for SESS in "$SESSION" "$@"; do
  echo "=== session $SESS ==="
  python3 "$HERE/hermes_agentsession_to_trace.py" --session "$SESS" -o "$WORK/$SESS.json" || continue

  # A map that points at this script's own copy of the adapter.
  python3 - "$HERE" "$WORK/$SESS.map.json" <<'PY'
import json, sys
here, out = sys.argv[1], sys.argv[2]
m = json.load(open(f"{here}/hermes_agentest_map.json"))
m["dialect"] = f"file:{here}/hermes_agentest_adapter.py"
json.dump(m, open(out, "w"), ensure_ascii=False, indent=1)
PY

  "$AGENTEST_BIN" std import \
      --map "$WORK/$SESS.map.json" \
      --tools "$HERE/hermes_agentest_tools.json" \
      --out "$WORK/$SESS.otlp.json" \
      "$WORK/$SESS.json" || continue

  # PYTHONHASHSEED=0 keeps the report byte-identical across runs (a rule
  # iterates a set of tool names, so the detail string order depends on it).
  PYTHONHASHSEED=0 "$AGENTEST_BIN" std run \
      --otlp "$WORK/$SESS.otlp.json" \
      --format md
  echo
done
