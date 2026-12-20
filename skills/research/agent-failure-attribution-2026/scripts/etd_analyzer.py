#!/usr/bin/env python3
"""Error Token Density (ETD) analyzer for local Hermes sessions.

Implements the Cost of Failure metric from arXiv:2611.35727 (Wang et al. 2026-11)
against the real `~/.hermes/state.db` message log.

ETD(tau) = |tau_err| / |tau|
  tau_err = tokens of failed actions + their error feedback
  |tau|   = tokens of the whole accumulated interaction history

The paper's finding: success collapses from 40.1% at ETD=0 to 6.7% at ETD>=0.4
on ALFWorld. Retained failure content is not inert -- it taxes later decisions
beyond the raw token cost of context growth.

Local extension beyond the paper: the paper's ETD is a single scalar over a
whole trajectory. For a long-running agent the more actionable question is
*where in the run* the density jumps. This tool reports per-position ETD
buckets and the first "failure contamination point" (the first turn after which
ETD exceeds a threshold and never falls back).

Usage:
    python3 etd_analyzer.py                     # summary over all cron sessions
    python3 etd_analyzer.py --session <sid>     # per-turn breakdown for one session
    python3 etd_analyzer.py --limit 200         # limit sessions scanned
    python3 etd_analyzer.py --json              # machine-readable output

Reads the DB read-only. No writes.
"""

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict

DEFAULT_DB = os.path.expanduser("~/.hermes/state.db")


def _iter_tool_results(cur, session_id):
    """Yield (position, tool_name, is_failure, err_chars, total_chars) per tool result.

    A tool result counts as a failure when its structured payload reports an
    error: `status == "error"`, a non-null `error`, or a non-zero `exit_code`.
    Payload shape varies by tool, so we probe several keys and also fall back
    to a textual scan for well-known error markers.
    """
    q = """
        SELECT m.id, m.content, m.tool_name, tc.tool_calls
        FROM messages m
        LEFT JOIN messages a ON a.session_id = m.session_id AND a.role='assistant'
        WHERE m.session_id = ? AND m.role='tool'
        ORDER BY m.id
    """
    # tool_calls on tool rows is null; use tool_name if set, else parse assistant
    # rows separately. Kept simple: tool_name column first, fallback to "".
    rows = cur.execute(q, (session_id,)).fetchall()

    # Map tool_call_id -> name from assistant rows
    names = {}
    for (tcid,) in cur.execute(
        "SELECT tool_call_id FROM messages WHERE session_id=? AND role='tool' AND tool_call_id IS NOT NULL",
        (session_id,),
    ):
        names[tcid] = None
    for (tc_json,) in cur.execute(
        "SELECT tool_calls FROM messages WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL",
        (session_id,),
    ):
        try:
            for tc in json.loads(tc_json):
                fn = (tc.get("function") or {}).get("name")
                if fn:
                    names[fn] = fn
        except Exception:
            continue

    out = []
    for (mid, content, tool_name, _) in rows:
        content = content or ""
        failed, detail = classify_failure(content)
        out.append({
            "id": mid,
            "name": tool_name or "",
            "failed": failed,
            "err_chars": detail,
            "total_chars": len(content),
        })
    return out


ERROR_TEXT_MARKERS = (
    "Traceback (most recent call last)",
    "command not found",
    "No module named",
    "Permission denied",
    "Connection refused",
    "HTTP Error",
)

# Tools whose payload is a *document* rather than a status envelope. A
# web_search / web_extract payload embeds per-result "error" fields for
# individual URLs, and the tool as a whole can still have succeeded. Scoring
# those as tool failures inflates ETD with false positives -- verified on
# this machine: a 30 KB web_extract payload with 4/5 successful URLs was
# counted as one "failure" purely because one nested result had "error".
DOCUMENT_TOOLS = ("web_search", "web_extract")


def classify_failure(content, tool_name=None):
    """Return (is_failure, error_char_count).

    A tool result counts as a failure only when the CALL as a whole failed,
    not when some nested part of a successful payload mentions an error.
    """
    if not content:
        return False, 0
    stripped = content.strip()
    if stripped.startswith("{"):
        try:
            j = json.loads(stripped)
        except Exception:
            j = None
        if isinstance(j, dict):
            failed = False
            # 1. explicit status envelope
            if j.get("status") == "error":
                failed = True
            # 2. an error message that is a top-level tool error
            #    (a bare string), not a nested document field
            err = j.get("error")
            if isinstance(err, str) and err.strip():
                failed = True
            # 3. non-zero exit code. Only trust it when the tool actually
            #    reported a non-zero exit; a bare `exit_code` on a payload
            #    that also carries a real output payload can be a benign
            #    non-match (grep/diff style). Require stderr-like evidence
            #    OR an explicitly negative/timeout code.
            ec = j.get("exit_code")
            if ec not in (None, 0, "0") and not failed:
                try:
                    ecn = int(ec)
                except (TypeError, ValueError):
                    ecn = None
                # 124 = timeout convention, negative = signal/kill: real failure
                if ecn is not None and (ecn < 0 or ecn == 124):
                    failed = True
                else:
                    out = str(j.get("output") or "")
                    if j.get("stderr") or "Traceback" in out or \
                            "error" in out.lower()[:400]:
                        failed = True
            if failed:
                err_chars = len(str(j.get("error") or "")) + \
                    len(str(j.get("stderr") or "")) + len(str(j.get("output") or ""))
                if err_chars == 0:
                    err_chars = min(len(content), 200)
                return True, err_chars
            return False, 0
    # Non-JSON payload: document tools (web_search / web_extract) return prose.
    # An "error" word inside a fetched page is NOT a tool failure.
    if tool_name in DOCUMENT_TOOLS:
        return False, 0
    for m in ERROR_TEXT_MARKERS:
        if m in content:
            return True, len(content)
    return False, 0


def compute_etd(cur, session_id, api_call_count=None, input_tokens=None):
    """Compute per-turn ETD trajectory for one session.

    Returns dict with:
      total_chars, err_chars, etd (final), n_tool, n_fail,
      per_turn list of {id, name, failed, cum_etd},
      contamination_point (id of first turn after which cum_etd >= threshold
        and never falls back), or None,
      refeed_tokens / refeed_share -- the rigorous "contextual pollution"
        cost, expressed against the session's real input_tokens.

    refeed accounting: a failure turn stays in the context and is re-presented
    to the model on every subsequent API call. With `api_call_count` calls in
    the session and the failure at turn i, the failure is presented roughly
    (api_call_count - i) times. Its cost is therefore
        pollution_tokens * (api_call_count - i)
    and the share is refeed_tokens / input_tokens, using the session's own
    reported cumulative input tokens as the denominator -- the real number of
    context tokens the model was actually fed, including cache reads.
    """
    rows = cur.execute(
        "SELECT id, content, tool_name, tool_call_id FROM messages "
        "WHERE session_id=? AND role='tool' ORDER BY id",
        (session_id,),
    ).fetchall()

    # Map tool_call_id -> tool name from the assistant messages that issued
    # the calls. The `tool_name` column on tool rows is usually NULL, and
    # without the real name we cannot tell a status envelope from a
    # document payload (web_search / web_extract).
    name_by_call_id = {}
    for (tc_json,) in cur.execute(
        "SELECT tool_calls FROM messages "
        "WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL",
        (session_id,),
    ):
        try:
            for tc in json.loads(tc_json):
                fn = (tc.get("function") or {}).get("name")
                cid = tc.get("id") or tc.get("call_id")
                if fn and cid:
                    name_by_call_id[cid] = fn
        except Exception:
            continue

    per_turn = []
    cum_total = 0
    cum_err = 0
    for (mid, content, tool_name, tcid) in rows:
        content = content or ""
        resolved_name = tool_name or name_by_call_id.get(tcid) or ""
        failed, err_chars = classify_failure(content, resolved_name)
        # The *action* text is in the assistant message; approximate the action
        # footprint by the assistant text that produced the tool call. We use a
        # conservative fixed action footprint since the paper counts tokens of
        # the failed action AND its feedback.
        act_chars = ACTION_FOOTPRINT
        cum_total += len(content) + act_chars
        cum_err += (err_chars + act_chars) if failed else 0
        per_turn.append({
            "id": mid,
            "name": resolved_name,
            "failed": failed,
            "err_chars": err_chars,
            "total_chars": len(content),
            "cum_etd": (cum_err / cum_total) if cum_total else 0.0,
        })

    final_etd = (cum_err / cum_total) if cum_total else 0.0

    # Contamination point: the FIRST turn i such that cumulative ETD is at or
    # above threshold for every turn from i onwards (i.e. it never recovers).
    # A later crossing that later recovers does NOT qualify.
    THRESH = 0.10
    contamination = None
    for i in range(len(per_turn)):
        tail = per_turn[i:]
        if tail and all(float(u["cum_etd"]) >= THRESH for u in tail):
            contamination = per_turn[i]["id"]
            break

    # Cumulative re-feed cost: every failure turn stays in the context and is
    # re-presented to the model on every subsequent turn. This is the local
    # translation of the paper's "contextual pollution" claim -- the tax is
    # not the size of the error, it is the error's size multiplied by how many
    # later turns it rides along in.
    refeed_chars = 0
    n_calls = api_call_count if api_call_count else len(per_turn)
    for i, t in enumerate(per_turn):
        if t["failed"]:
            pollution = t["err_chars"] + ACTION_FOOTPRINT
            # number of later API calls that still carry this failure
            presentations = max(1, n_calls - i)
            refeed_chars += pollution * presentations

    # tokens (~4 chars/token for mixed CJK/latin; conservative for CJK)
    refeed_tokens = refeed_chars / 4.0
    refeed_share = None
    if input_tokens:
        refeed_share = refeed_tokens / input_tokens

    n_fail = sum(1 for t in per_turn if t["failed"])
    return {
        "session_id": session_id,
        "total_chars": cum_total,
        "err_chars": cum_err,
        "etd": final_etd,
        "n_tool": len(per_turn),
        "n_fail": n_fail,
        "fail_rate": (n_fail / len(per_turn)) if per_turn else 0.0,
        "refeed_chars": refeed_chars,
        "refeed_tokens": refeed_tokens,
        "refeed_share": refeed_share,
        "contamination_point": contamination,
        "per_turn": per_turn,
    }


ACTION_FOOTPRINT = 40  # conservative avg chars for the assistant action text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--session", default=None, help="single session id")
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--min-tools", type=int, default=4,
                    help="only sessions with >= this many tool calls")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print(f"DB not found: {args.db}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    cur = conn.cursor()

    if args.session:
        r = compute_etd(cur, args.session)
        if args.json:
            print(json.dumps(r, indent=2, ensure_ascii=False))
        else:
            print(f"session {r['session_id']}")
            print(f"  tool calls : {r['n_tool']}  failures: {r['n_fail']} "
                  f"({r['fail_rate']:.1%})")
            print(f"  final ETD  : {r['etd']:.4f}")
            print(f"  re-feed cost: {r['refeed_chars']} chars "
                  f"({r['refeed_share']:.1%} of context volume)")
            print(f"  contamination point: {r['contamination_point']}")
            print("  per-turn cumulative ETD:")
            for t in r["per_turn"]:
                mark = "FAIL" if t["failed"] else "    "
                print(f"    {t['id']:>7} {mark} {t['name'][:28]:<28} "
                      f"cum_etd={t['cum_etd']:.4f}")
        return 0

    # bulk scan
    q = """
        SELECT s.id, s.title, s.source, s.message_count, s.tool_call_count,
               s.started_at, s.end_reason, s.api_call_count, s.input_tokens,
               s.cache_read_tokens, s.cache_write_tokens
        FROM sessions s
        WHERE s.source='cron' AND s.tool_call_count >= ?
        ORDER BY s.started_at DESC
        LIMIT ?
    """
    sessions = cur.execute(q, (args.min_tools, args.limit)).fetchall()

    results = []
    for (sid, title, source, mc, tc, started, end_reason, api_calls, in_tok,
         cache_read, cache_write) in sessions:
        # Total context tokens actually fed to the model = fresh input +
        # cache reads + cache writes. `input_tokens` alone EXCLUDES cache
        # reads, so using it as the denominator understates the context and
        # can push the pollution share above 100%.
        total_ctx_tokens = (in_tok or 0) + (cache_read or 0) + (cache_write or 0)
        r = compute_etd(cur, sid, api_call_count=api_calls,
                        input_tokens=total_ctx_tokens)
        r["title"] = title
        r["started_at"] = started
        r["end_reason"] = end_reason
        r["input_tokens"] = in_tok
        r["cache_read_tokens"] = cache_read
        r["total_ctx_tokens"] = total_ctx_tokens
        r["api_call_count"] = api_calls
        results.append(r)

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return 0

    print(f"Scanned {len(results)} cron sessions "
          f"(tool_call_count >= {args.min_tools}) from {args.db}\n")

    # bucket by ETD, mirroring the paper's Table 1 buckets
    buckets = [(0.0, 0.0), (0.0, 0.1), (0.1, 0.2), (0.2, 0.4), (0.4, 1.01)]
    names = ["ETD=0      ", "(0.0,0.1) ", "[0.1,0.2) ", "[0.2,0.4) ", ">=0.4     "]
    counts = [0] * len(buckets)
    for r in results:
        e = r["etd"]
        for i, (lo, hi) in enumerate(buckets):
            if (e == 0 and lo == 0 and hi == 0) or (lo <= e < hi):
                counts[i] += 1
                break
    print("ETD distribution (cf. paper Table 1 buckets):")
    for n, c in zip(names, counts):
        pct = c / len(results) * 100 if results else 0
        bar = "#" * int(pct / 2)
        print(f"  {n} {c:>4} ({pct:5.1f}%) {bar}")

    fails = [r for r in results if r["n_fail"]]
    print(f"\nSessions with >=1 failed tool call: {len(fails)}/{len(results)}")
    if fails:
        tot_tools = sum(r["n_tool"] for r in results)
        tot_fail = sum(r["n_fail"] for r in results)
        print(f"  tool-level failure rate: {tot_fail}/{tot_tools} = "
              f"{tot_fail/tot_tools:.1%}")

    # Rigorous denominator: total context tokens actually fed to the model
    # (fresh input + cache reads + cache writes).
    with_input = [r for r in results if r.get("refeed_share") is not None]
    if with_input:
        tot_refeed_tok = sum(r["refeed_tokens"] for r in with_input)
        tot_ctx_tok = sum((r.get("total_ctx_tokens") or 0) for r in with_input)
        if tot_ctx_tok:
            print(f"\nContextual pollution cost (retained failure content, "
                  f"re-fed on every later API call):")
            print(f"  {tot_refeed_tok:,.0f} re-fed tokens out of "
                  f"{tot_ctx_tok:,.0f} total context tokens "
                  f"= {tot_refeed_tok/tot_ctx_tok:.1%}")
            print(f"  across {len(with_input)} sessions with reported token "
                  f"usage")
            over = [r for r in with_input if r.get("refeed_share", 0) > 1.0]
            if over:
                print(f"  !! {len(over)} sessions exceed 100% -- accounting "
                      f"bug, investigate before trusting these numbers")

    contaminated = [r for r in results if r["contamination_point"] is not None]
    print(f"\nSessions with a persistent contamination point (cum ETD >= 0.10 "
          f"and never recovers): {len(contaminated)}/{len(results)} "
          f"({len(contaminated)/max(len(results),1):.1%})")

    # worst offenders
    worst = sorted(results, key=lambda r: -r["refeed_tokens"])[:12]
    print("\nTop-12 by re-fed failure tokens:")
    for r in worst:
        sh = f"{r['refeed_share']:.1%}" if r.get("refeed_share") is not None else "n/a"
        print(f"  {r['refeed_tokens']:>9,.0f} tok  share={sh:>6}  "
              f"etd={r['etd']:.3f}  fail={r['n_fail']}/{r['n_tool']}  "
              f"{(r['title'] or r['session_id'])[:44]}")

    # correlation between ETD and session length / failure count
    if len(results) >= 3:
        xs = [r["n_tool"] for r in results]
        ys = [r["etd"] for r in results]
        try:
            n = len(xs)
            mx, my = sum(xs)/n, sum(ys)/n
            num = sum((x-mx)*(y-my) for x, y in zip(xs, ys))
            den = (sum((x-mx)**2 for x in xs)*sum((y-my)**2 for y in ys))**0.5
            print(f"\nPearson r(n_tool, final ETD) = {num/den:.3f} "
                  f"(n={n}; n>1 means longer runs accumulate more error content)")
        except ZeroDivisionError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
