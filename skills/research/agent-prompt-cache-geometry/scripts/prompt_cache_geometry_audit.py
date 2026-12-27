"""Prompt-cache geometry audit for Hermes.

Measures, from REAL artifacts on this machine (read-only, no provider calls):

  1. Cache spend decomposition   -- read / write / input / output shares.
     Frames (arXiv:2612.25352) shows a healthy hit rate can still hide a bill
     where cache WRITES dominate. Hit rate alone is not the metric.
  2. Write-never-read waste      -- tokens written to the cache that no later
     request read back (pure waste at the 1.25x write multiplier).
  3. Prefix geometry             -- where the cached prefix actually ends, using
     the system prompts Hermes really sent (state.db.system_prompts) and the
     first byte that differs between the modal prompt and each other prompt.
  4. Skills-index churn          -- how many bytes a one-line skill description
     edit forces to be re-sent, and how many distinct index states the machine
     has actually sent.
  5. Ledger persistence           -- Hermes computes a rich per-turn cache-miss
     ledger (cause + confidence + divergence point) but keeps it in memory
     only. This probe reports whether any persisted table holds it.

Read-only: opens state.db with mode=ro, writes nothing.

Usage:
    python3 prompt_cache_geometry_audit.py [--json] [--days N]
Exit codes: 0 = audit ran (findings may still be present), 2 = probe error.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import os
import sqlite3
import statistics
import sys

def _hermes_home() -> str:
    """Resolved at CALL time, not import time: HERMES_HOME must be honoured when
    the script is launched with a different environment (tests, audits of a
    copied tree)."""
    return os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")


def _state_db() -> str:
    return os.path.join(_hermes_home(), "state.db")

# Provider-neutral multipliers. Anthropic-style: write 1.25x (5m) / 2.0x (1h),
# read 0.05-0.10x, input 1x, output 5x. Frames §2.1. Multipliers are stated
# explicitly so a reader can swap them; the TOKEN ratios are the hard number.
M = {"read": 0.10, "write": 1.25, "input": 1.0, "output": 5.0}


def _open_ro(path: str) -> sqlite3.Connection:
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _est_tokens(s: str) -> int:
    """Rough token count: CJK ~1.6 chars/token, ASCII ~3.7 chars/token."""
    cjk = sum(1 for ch in s if "一" <= ch <= "鿿")
    return int(cjk / 1.6 + (len(s) - cjk) / 3.7)


def _divergence(a: str, b: str) -> int:
    """Byte offset of the first difference (len(a) when a is a proper prefix)."""
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _index_span(prompt: str) -> tuple[str | None, int, int]:
    """(state-hash, start, end) of the skills-index block inside a system prompt."""
    s = prompt.find("<available_skills>")
    e = prompt.find("</available_skills>")
    if s < 0 or e < 0:
        return None, 0, 0
    blk = prompt[s:e]
    return hashlib.sha256(blk.encode("utf-8")).hexdigest()[:12], s, e


# --------------------------------------------------------------------------
# 1 + 2. cache spend decomposition and write-never-read waste
# --------------------------------------------------------------------------
def audit_spend(conn: sqlite3.Connection, days: int | None) -> dict:
    cutoff = None
    if days:
        cutoff = (datetime.datetime.now().timestamp() - days * 86400)
    where = "WHERE started_at >= ?" if cutoff else ""
    args = (cutoff,) if cutoff else ()

    totals = {"read": 0, "write": 0, "input": 0, "output": 0, "calls": 0, "sessions": 0}
    per_source = []
    for r in conn.execute(f"""
        SELECT source,
               SUM(COALESCE(cache_read_tokens,0))  cread,
               SUM(COALESCE(cache_write_tokens,0)) cwrite,
               SUM(COALESCE(input_tokens,0))       inp,
               SUM(COALESCE(output_tokens,0))      out,
               SUM(COALESCE(api_call_count,0))     calls,
               COUNT(*) n
        FROM sessions {where} GROUP BY source""", args):
        per_source.append(dict(r))
        totals["read"] += r["cread"] or 0
        totals["write"] += r["cwrite"] or 0
        totals["input"] += r["inp"] or 0
        totals["output"] += r["out"] or 0
        totals["calls"] += r["calls"] or 0
        totals["sessions"] += r["n"] or 0

    def sp(r):
        g = r.get("cread", r.get("cache_read_tokens", 0)) or 0
        w = r.get("cwrite", r.get("cache_write_tokens", 0)) or 0
        i = r.get("inp", r.get("input_tokens", 0)) or 0
        o = r.get("out", r.get("output_tokens", 0)) or 0
        return g * M["read"] + w * M["write"] + i * M["input"] + o * M["output"]

    grand = sum(sp(r) for r in per_source) or 1.0
    for r in per_source:
        r["spend_equiv"] = sp(r)
        r["share_of_total_pct"] = round(100 * sp(r) / grand, 2)

    never_read = list(conn.execute(f"""
        SELECT id, source, started_at, api_call_count,
               cache_read_tokens, cache_write_tokens, input_tokens
        FROM sessions {where.replace('WHERE', 'WHERE') + (' AND ' if where else 'WHERE ')}
          COALESCE(cache_write_tokens,0) > 0
          AND COALESCE(cache_read_tokens,0) * 3 < COALESCE(cache_write_tokens,0)
        ORDER BY cache_write_tokens DESC""", args))
    waste_tokens = sum(r["cache_write_tokens"] or 0 for r in never_read)

    spend_mix = {
        "cache_read_pct": round(100 * totals["read"] * M["read"] / grand, 2),
        "cache_write_pct": round(100 * totals["write"] * M["write"] / grand, 2),
        "input_pct": round(100 * totals["input"] * M["input"] / grand, 2),
        "output_pct": round(100 * totals["output"] * M["output"] / grand, 2),
    }
    return {
        "totals": totals,
        "spend_mix": spend_mix,
        "per_source": sorted(per_source, key=lambda r: -r["spend_equiv"]),
        "write_never_read": {
            "sessions": len(never_read),
            "tokens": waste_tokens,
            "spend_equiv": round(waste_tokens * M["write"], 1),
            "samples": [dict(r) for r in never_read[:10]],
        },
    }


# --------------------------------------------------------------------------
# 3 + 4. prefix geometry and skills-index churn
# --------------------------------------------------------------------------
def audit_geometry(conn: sqlite3.Connection, top_n: int = 25, reference: str | None = None) -> dict:
    """Prefix geometry.

    ``reference`` picks WHICH prompt is the reference for the divergence
    measurement. Default: the most recently used prompt. A synthetic layout
    must be measured against ITSELF (pass its hash explicitly), otherwise the
    comparison silently measures a different prompt and reports a rosy number.
    """
    prompts = {r["hash"]: (r["prompt"] or "")
               for r in conn.execute("SELECT hash, prompt FROM system_prompts")}
    if not prompts:
        return {"error": "no system_prompts rows"}

    recent = []
    for r in conn.execute("""SELECT system_prompt_hash h, MAX(started_at) ls,
                                 SUM(COALESCE(api_call_count,0)) calls
        FROM sessions WHERE system_prompt_hash IS NOT NULL GROUP BY h"""):
        recent.append((float(r["ls"]), r["h"], r["calls"]))
    recent.sort(reverse=True)
    top = [(h, calls) for _, h, calls in recent[:top_n] if h in prompts]
    if not top:
        return {"error": "no recent prompts"}

    if reference and reference in prompts:
        modal_hash = reference
        modal_calls = next((c for h, c in top if h == modal_hash), 0)
        # the reference is compared against every OTHER prompt, itself included
        candidates = top + [(h, 0) for h in prompts if h != modal_hash][:max(0, top_n - len(top))]
    else:
        modal_hash, modal_calls = top[0]
        candidates = top
    modal = prompts[modal_hash]

    divergences = []
    for h, calls in candidates:
        p = prompts[h]
        off = _divergence(modal, p)
        divergences.append({
            "hash": h[:12], "calls": calls, "len": len(p),
            "diverges_at": off,
            "shared_pct": round(100 * off / max(1, len(p)), 1),
            "resent_bytes": len(p) - off,
            "resent_pct": round(100 * (len(p) - off) / max(1, len(p)), 1),
        })

    # skills-index block in the modal prompt
    state, idx_start, idx_end = _index_span(modal)
    churn = {}
    if state:
        idx_text = modal[idx_start:idx_end]
        lines = idx_text.split("\n")
        entry_lines = [(i, l) for i, l in enumerate(lines) if l.startswith("    - ")]
        # byte offset of each entry line inside the whole prompt
        offsets = []
        acc = idx_start
        for i, l in enumerate(lines):
            offsets.append((i, acc))
            acc += len(l) + 1

        def resent_from(line_i):
            abs_off = dict(offsets)[line_i]
            return abs_off, len(modal) - abs_off

        churn = {
            "index_start": idx_start,
            "index_end": idx_end,
            "index_len": idx_end - idx_start,
            "index_pct_of_prompt": round(100 * (idx_end - idx_start) / max(1, len(modal)), 1),
            "stable_head_bytes": idx_start,
            "stable_head_pct": round(100 * idx_start / max(1, len(modal)), 1),
            "index_entries": len(entry_lines),
            "index_tokens_est": _est_tokens(idx_text),
            "prompt_tokens_est": _est_tokens(modal),
        }
        for label, pick in (("first_entry", 0),
                            ("quarter", len(entry_lines) // 4),
                            ("half", len(entry_lines) // 2),
                            ("last_entry", max(0, len(entry_lines) - 1))):
            if not entry_lines:
                break
            li = entry_lines[min(pick, len(entry_lines) - 1)][0]
            off, down = resent_from(li)
            churn[f"edit_{label}"] = {
                "at_byte": off,
                "resent_bytes": down,
                "resent_pct": round(100 * down / max(1, len(modal)), 1),
                "resent_tokens_est": _est_tokens(modal[off:]),
            }

    # distinct index states actually sent, over ALL sessions
    states = collections.Counter()
    first_seen = {}
    for r in conn.execute("""SELECT system_prompt_hash h, MAX(started_at) ls,
                                     SUM(COALESCE(api_call_count,0)) calls
        FROM sessions WHERE system_prompt_hash IS NOT NULL GROUP BY h"""):
        p = prompts.get(r["h"])
        if not p:
            continue
        st, _, _ = _index_span(p)
        if st:
            states[st] += 1
            first_seen[st] = max(first_seen.get(st, 0), float(r["ls"]))

    # month-by-month index share
    monthly = collections.defaultdict(list)
    for r in conn.execute("""SELECT started_at, system_prompt_hash h FROM sessions
                              WHERE system_prompt_hash IS NOT NULL AND started_at IS NOT NULL"""):
        p = prompts.get(r["h"])
        if not p:
            continue
        _, s, e = _index_span(p)
        if s:
            m = datetime.datetime.fromtimestamp(float(r["started_at"])).strftime("%Y-%m")
            monthly[m].append(100 * (e - s) / max(1, len(p)))

    return {
        "distinct_prompts": len(prompts),
        "modal_hash": modal_hash[:12],
        "modal_len": len(modal),
        "prompt_len_median": statistics.median(len(p) for p in prompts.values()),
        "divergences": divergences,
        "skills_index": churn,
        "distinct_index_states_sent": len(states),
        "index_states_top": dict(states.most_common(10)),
        "index_share_by_month": {m: round(statistics.median(v), 1) for m, v in sorted(monthly.items())},
    }


# --------------------------------------------------------------------------
# 5. is the miss ledger persisted?
# --------------------------------------------------------------------------
def audit_persistence(conn: sqlite3.Connection) -> dict:
    tabs = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    suspicious = [t for t in tabs if any(k in t.lower() for k in ("cache", "miss", "diverg", "prefix"))]
    found = {}
    for t in suspicious:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
        n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        found[t] = {"rows": n, "columns": cols}
    # a column anywhere holding a miss report?
    holders = []
    for t in tabs:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
        for c in cols:
            if any(k in c.lower() for k in ("cache_miss", "diverg", "miss_cause", "miss_conf")):
                holders.append(f"{t}.{c}")
    return {
        "cache_related_tables": found,
        "columns_holding_a_miss_report": holders,
        "ledger_persisted": bool(holders),
        "note": ("Hermes computes a rich per-turn miss ledger "
                 "(agent/prompt_cache_lifecycle/miss.py: cause + confidence + diverged_at) "
                 "but holds it in an in-process OrderedDict (_BY_SESSION, cap 512). "
                 "No state.db table stores it, so 'why did last week's cache miss?' "
                 "has no persisted answer."),
    }


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--days", type=int, default=None, help="restrict the spend audit to the last N days")
    ap.add_argument("--reference", default=None,
                    help="system_prompt hash to use as the divergence reference (default: most recent)")
    args = ap.parse_args()

    state_db = _state_db()
    out: dict = {"hermes_home": _hermes_home(), "state_db": state_db, "multipliers": M}
    errors: list[str] = []
    try:
        conn = _open_ro(state_db)
    except Exception as exc:
        print(f"ERROR: cannot open {state_db}: {exc}", file=sys.stderr)
        return 2

    for name, fn in (("spend", lambda: audit_spend(conn, args.days)),
                     ("geometry", lambda: audit_geometry(conn, reference=args.reference)),
                     ("persistence", lambda: audit_persistence(conn))):
        try:
            out[name] = fn()
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}

    out["probe_errors"] = errors
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 1 if errors else 0

    s = out["spend"]
    if "error" not in s:
        print("=" * 76)
        print("1. CACHE SPEND DECOMPOSITION  (hit rate is NOT the metric)")
        print("=" * 76)
        t = s["totals"]
        print(f"  sessions={t['sessions']:,}  api_calls={t['calls']:,}")
        print(f"  tokens: read={t['read']:,}  write={t['write']:,}  input={t['input']:,}  output={t['output']:,}")
        for k, v in s["spend_mix"].items():
            print(f"    {k:<20} {v:>6.2f}%")
        print("\n  per source:")
        for r in s["per_source"]:
            print(f"    {r['source']:<12} n={r['n']:<5} calls={r['calls']:<7} "
                  f"write={r['cwrite']:>12,} read={r['cread']:>14,} share={r['share_of_total_pct']:>5.1f}%")
        w = s["write_never_read"]
        print(f"\n  WRITE-NEVER-READ: {w['sessions']} sessions, {w['tokens']:,} tokens "
              f"({w['spend_equiv']:,} spend-equiv at {M['write']}x)")

    g = out["geometry"]
    if "error" not in g:
        print("\n" + "=" * 76)
        print("2. PREFIX GEOMETRY  (where the cached prefix actually ends)")
        print("=" * 76)
        print(f"  distinct prompts={g['distinct_prompts']:,}  median len={g['prompt_len_median']:,} chars")
        print(f"  modal prompt {g['modal_hash']} len={g['modal_len']:,}")
        for d in g["divergences"][:8]:
            print(f"    {d['hash']} calls={d['calls']:<6} diverges@{d['diverges_at']:>8,} "
                  f"({d['shared_pct']:>5.1f}% shared) re-sent={d['resent_pct']:>5.1f}%")
        si = g.get("skills_index") or {}
        if si:
            print(f"\n  skills index: {si['index_len']:,} chars = {si['index_pct_of_prompt']}% of prompt, "
                  f"{si['index_entries']} entries (~{si['index_tokens_est']:,} tok)")
            print(f"  stable head above it: {si['stable_head_bytes']:,} chars ({si['stable_head_pct']}%)")
            for k in ("edit_first_entry", "edit_quarter", "edit_half", "edit_last_entry"):
                if k in si:
                    v = si[k]
                    print(f"    {k:<18} re-sends {v['resent_bytes']:>8,} bytes "
                          f"({v['resent_pct']:>5.1f}%, ~{v['resent_tokens_est']:,} tok)")
            print(f"  distinct index states actually sent: {g['distinct_index_states_sent']}")
            print(f"  index share of prompt by month: {g['index_share_by_month']}")

    p = out["persistence"]
    if "error" not in p:
        print("\n" + "=" * 76)
        print("3. MISS-LEDGER PERSISTENCE")
        print("=" * 76)
        print(f"  cache-related tables: {list(p['cache_related_tables'].keys())}")
        print(f"  ledger_persisted: {p['ledger_persisted']}")
        print(f"  {p['note']}")

    if errors:
        print("\nPROBE ERRORS:")
        for e in errors:
            print(f"  {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
