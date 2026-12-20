#!/usr/bin/env python3
"""Failure-layer attribution for local Hermes cron incidents.

Implements the *layered* failure analysis from arXiv:2611.13254
("Dependable Long-Horizon LLM Agents") against this machine's real data.

The paper's central empirical claim: a large share of agent failures are NOT
the agent's fault -- they are harness-level faults that the agent-level
symptom taxonomy cannot represent. In the paper, 45% of the hand-crafted
Who&When runs ended with a provider content-filter crash after which the
harness emitted a final answer no agent had produced, and the corpus
attributed 21 of those 25 runs to an agent that was not responsible.

This script measures the same thing locally by classifying every incident in
`~/.hermes/cron/executions.db::cron_incidents` into a root-cause layer, and
compares Error Token Density between sessions that produced an incident and
sessions that did not.

Layers:
  agent-layer    -- the agent itself failed to complete the task
  harness/infra  -- gateway/provider/claim-ownership/worker-dispatch fault
  script-layer   -- a helper script exited non-zero
  other          -- unclassified

Usage:
    python3 failure_layer_attribution.py
    python3 failure_layer_attribution.py --json
"""

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from etd_analyzer import compute_etd  # noqa: E402

CST = dt.timezone(dt.timedelta(hours=8))
STATE_DB = os.path.expanduser("~/.hermes/state.db")
EXEC_DB = os.path.expanduser("~/.hermes/cron/executions.db")

# Patterns that mark a harness/infrastructure fault rather than an agent
# decision failure. Matched against the incident error text.
HARNESS_PAT = re.compile(
    r"GatewayUnavailable|service_draining|Gateway draining|Gateway incompatible"
    r"|HTTP 429|HTTP 402|insufficient balance|用量上限|Token Plan"
    r"|admission missing|durable fire claim|Cron execution unverified"
    r"|worker dispatch failed|worker exited|ownership acknowledgement"
    r"|restart-safe cron worker",
    re.I,
)


def classify_layer(failure_type, error):
    """Classify an incident into a root-cause layer."""
    err = error or ""
    if failure_type == "script" or err.startswith("Script exited"):
        return "script-layer"
    if HARNESS_PAT.search(err):
        return "harness/infra"
    if failure_type == "agent":
        return "agent-layer"
    return "other"


def med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-tools", type=int, default=4)
    args = ap.parse_args()

    st = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    ex = sqlite3.connect(f"file:{EXEC_DB}?mode=ro", uri=True)
    c, e = st.cursor(), ex.cursor()

    # --- ETD per cron session ---
    rows = c.execute(
        """select s.id, s.title, s.started_at, s.api_call_count, s.input_tokens,
                  s.cache_read_tokens, s.cache_write_tokens, s.tool_call_count
           from sessions s where s.source='cron' and s.tool_call_count >= ?""",
        (args.min_tools,),
    ).fetchall()
    sess = {}
    for (sid, title, started, ac, it, cr, cw, tc) in rows:
        r = compute_etd(c, sid, api_call_count=ac,
                        input_tokens=(it or 0) + (cr or 0) + (cw or 0))
        r.update(session_id=sid, title=title,
                 started=dt.datetime.fromtimestamp(started, CST), tc=tc)
        sess[sid] = r

    # --- incidents -> nearest session ---
    tlist = sorted((s["started"], sid) for sid, s in sess.items())

    def nearest(ts):
        best = None
        for (t, sid) in tlist:
            d = abs((t - ts).total_seconds())
            if d <= 3600 and (best is None or d < best[0]):
                best = (d, sid)
        return best

    inc_rows = e.execute(
        "select job_id, first_seen_at, failure_type, state, error "
        "from cron_incidents").fetchall()
    all_layers = Counter()
    matched = []
    for jid, stt, ft, state, err in inc_rows:
        t = dt.datetime.fromisoformat(stt)
        if t.tzinfo is None:
            t = t.replace(tzinfo=CST)
        all_layers[classify_layer(ft, err)] += 1
        n = nearest(t)
        if n:
            matched.append((sess[n[1]], ft, classify_layer(ft, err), n[0]))

    inc_ids = {s["session_id"] for s, _, _, _ in matched}
    clean = [s for sid, s in sess.items() if sid not in inc_ids]
    incident = [s for s, _, _, _ in matched]

    out = {
        "n_incidents": len(inc_rows),
        "incident_layers": dict(all_layers),
        "non_agent_layer_share":
            round((all_layers["script-layer"] + all_layers["harness/infra"])
                  / max(len(inc_rows), 1), 4),
        "n_sessions_scanned": len(sess),
        "clean": {
            "n": len(clean),
            "median_etd": med([r["etd"] for r in clean]),
            "mean_etd": sum(r["etd"] for r in clean) / max(len(clean), 1),
            "median_fail_rate": med([r["fail_rate"] for r in clean]),
            "median_tools": med([r["n_tool"] for r in clean]),
        },
        "incident": {
            "n": len(incident),
            "median_etd": med([r["etd"] for r in incident]),
            "mean_etd": sum(r["etd"] for r in incident) / max(len(incident), 1),
            "median_fail_rate": med([r["fail_rate"] for r in incident]),
            "median_tools": med([r["n_tool"] for r in incident]),
        },
        "by_layer": {},
    }
    byb = defaultdict(list)
    for s, ft, b, d in matched:
        byb[b].append(s)
    for b, rs in byb.items():
        out["by_layer"][b] = {
            "n": len(rs),
            "median_etd": med([r["etd"] for r in rs]),
            "median_fail_rate": med([r["fail_rate"] for r in rs]),
            "median_tools": med([r["n_tool"] for r in rs]),
        }

    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    print("=" * 68)
    print("FAILURE-LAYER ATTRIBUTION  (local Hermes cron incidents)")
    print("=" * 68)
    print(f"\nIncidents analysed: {len(inc_rows)}")
    print("Root-cause layer (classified from error text, not from the "
          "failure_type label):")
    for k, v in all_layers.most_common():
        print(f"  {k:14s} {v:3d}  ({v/len(inc_rows):5.0%})")
    print(f"  => NON-agent-layer total: "
          f"{out['non_agent_layer_share']:.0%}")
    print("     (paper arXiv:2611.13254 reports 45% of failures were "
          "harness-level,")
    print("      attributed by the corpus to agents that were not "
          "responsible)")

    print(f"\n--- ETD: incident sessions vs clean sessions "
          f"({len(sess)} sessions with >={args.min_tools} tools) ---")
    for label, k in (("CLEAN   ", "clean"), ("INCIDENT", "incident")):
        d = out[k]
        print(f"  {label} n={d['n']:4d}  median_ETD={d['median_etd']:.4f}  "
              f"mean_ETD={d['mean_etd']:.4f}  "
              f"median_tool_fail_rate={d['median_fail_rate']:.4f}  "
              f"median_tools={d['median_tools']:.0f}")
    print("\n--- by layer (incidents matched to a session) ---")
    for b, d in sorted(out["by_layer"].items()):
        print(f"  {b:14s} n={d['n']:3d}  median_ETD={d['median_etd']:.4f}  "
              f"median_tool_fail_rate={d['median_fail_rate']:.4f}  "
              f"median_tools={d['median_tools']:.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
