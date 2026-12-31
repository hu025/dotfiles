#!/usr/bin/env python3
"""Audit-corpus denominator audit.

Answers one question: *when an agent audits its own history, is the population it
audits the population that actually ran?*

Three denominators are compared per cron job:

  D_expected  runs the schedule promised (locked denominator, computed forward
               from the schedule expression over the audit window)
  D_observed  runs the ledger recorded (executions.db)
  D_retained  run outputs still on disk (cron/output/<job>/*.md)

and two evidence channels are checked for marker fidelity:

  real_marker      a failure marker on its own line inside the Response section
  prompt_echo      the same marker text present only because the cron prompt
                   template was echoed into the artifact

Read-only. Opens sqlite with mode=ro, never writes to the audited tree.

Usage:
    python3 denominator_audit.py                # human-readable
    python3 denominator_audit.py --json         # machine-readable
    python3 denominator_audit.py --window 30    # audit window in days (default 45)
    python3 denominator_audit.py --root /path   # override hermes home
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from safe_write import safe_write_text  # noqa: F401  (optional helper)
except Exception:  # pragma: no cover - the script is self-contained without it
    safe_write_text = None

CST = timezone(timedelta(hours=8))

DEFAULT_HOME = os.path.expanduser("~/.hermes")
HERMES_SRC = os.path.expanduser("~/.hermes/hermes-agent")


def atomic_write(path: str, text: str) -> None:
    """Self-contained atomic write (tmp -> flush -> fsync -> os.replace).

    Deliberately inlined rather than imported: the skill must run from its own
    directory without depending on ~/.hermes/scripts being on sys.path.
    """
    import tempfile
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

# --- marker taxonomy -------------------------------------------------------
# A cron prompt template is echoed verbatim into every artifact, so the literal
# marker appears in EVERY file. Counting that literal is a 97% false positive.
# re.MULTILINE is REQUIRED: without it ^/$ only match string start/end, so a
# marker on its own line inside the file body never matches and the auditor
# reports "zero real failures" while missing every one of them.
MARKER_LINE = re.compile(r"^\s*\[CRON_FAILURE\]\s*$", re.M)
MARKER_ANYWHERE = re.compile(r"CRON_FAILURE")
ERROR_LINE = re.compile(r"(^|\s)([A-Za-z_][A-Za-z0-9_.]*Error|[A-Za-z_]*Exception)\s*:")
TRACEBACK = re.compile(r"Traceback \(most recent call last\)")

# A "Response" section header inside a cron artifact.
RESPONSE_HEADER = re.compile(r"^##\s*Response\s*$", re.M)


# --------------------------------------------------------------------------
# schedule expansion (the locked denominator)
# --------------------------------------------------------------------------
def _cron_field(spec: str, low: int, high: int) -> set[int]:
    """Expand one cron field into the set of matching values."""
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, _, step_s = part.partition("/")
            try:
                step = int(step_s)
            except ValueError:
                step = 1
            step = max(1, step)
        if part in ("*", ""):
            start, end = low, high
        elif "-" in part:
            a, _, b = part.partition("-")
            try:
                start, end = int(a), int(b)
            except ValueError:
                continue
        else:
            try:
                start = end = int(part)
            except ValueError:
                continue
        if start == end and step > 1:
            vals = list(range(start, high + 1, step))
        else:
            vals = list(range(start, end + 1, step))
        for v in vals:
            if low <= v <= high:
                out.add(v)
    return out


def expand_cron(expr: str, start: datetime, end: datetime, max_points: int = 200000):
    """Return the sorted datetimes a 5-field cron expression fires in [start, end).

    The window is HALF-OPEN, [start, end): the end instant is excluded. A closed
    interval double-counts the boundary instant, so "one day" would report 7
    firings for a 6-times-a-day schedule. Documented because D_expected is
    compared against a ledger that also treats its window as exclusive.
    """
    fields = expr.split()
    if len(fields) != 5:
        return []
    minute_f, hour_f, dom_f, mon_f, dow_f = fields
    minutes = _cron_field(minute_f, 0, 59)
    hours = _cron_field(hour_f, 0, 23)
    doms = _cron_field(dom_f, 1, 31)
    months = _cron_field(mon_f, 1, 12)
    dows = {(d - 1) % 7 for d in _cron_field(dow_f, 0, 7)}
    if not minutes or not hours or not months:
        return []
    dom_restricted = dom_f.strip() != "*"
    dow_restricted = dow_f.strip() != "*"

    cur = start.replace(second=0, microsecond=0)
    if cur < start:
        cur += timedelta(minutes=1)
    out = []
    guard = 0
    while cur < end and guard < max_points:   # half-open [start, end)
        guard += 1
        if cur.month not in months:
            cur = (cur.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
            continue
        wd = cur.weekday()  # Mon=0 .. Sun=6
        if dom_restricted and dow_restricted:
            ok = cur.day in doms or wd in dows
        elif dom_restricted:
            ok = cur.day in doms
        elif dow_restricted:
            ok = wd in dows
        else:
            ok = True
        if ok and cur.hour in hours and cur.minute in minutes:
            out.append(cur)
        cur += timedelta(minutes=1)
    return out


def expected_runs(job: dict, start: datetime, end: datetime) -> int:
    """Locked denominator: how many times the schedule said this job should fire."""
    sched = job.get("schedule") or {}
    kind = str(sched.get("kind", "")).lower()
    if kind == "interval":
        try:
            mins = int(sched.get("minutes") or 0)
        except (TypeError, ValueError):
            return 0
        if mins <= 0:
            return 0
        span = (end - start).total_seconds() / 60.0
        return int(span // mins)
    expr = sched.get("expr")
    if not expr:
        return 0
    if kind == "cron" or str(expr).count(" ") == 4:
        return len(expand_cron(str(expr), start, end))
    return 0


# --------------------------------------------------------------------------
# source-level retention caps (read the constant, do not hardcode it)
# --------------------------------------------------------------------------
def read_retention_caps(src_root: str = HERMES_SRC) -> dict:
    """Extract the retention constants from the Hermes source tree.

    These are the machines that shrink the denominator; reading them from
    source means the audit does not go stale when upstream changes them.
    """
    caps = {"output_keep_per_job": None, "max_terminal_executions": None,
            "output_keep_source": None, "executions_source": None}
    jobs_py = os.path.join(src_root, "cron", "jobs.py")
    exec_py = os.path.join(src_root, "cron", "executions.py")
    try:
        txt = open(jobs_py, encoding="utf-8", errors="replace").read()
        m = re.search(r"_CRON_OUTPUT_DEFAULT_KEEP\s*=\s*(\d+)", txt)
        if m:
            caps["output_keep_per_job"] = int(m.group(1))
            caps["output_keep_source"] = jobs_py
    except OSError:
        pass
    try:
        txt = open(exec_py, encoding="utf-8", errors="replace").read()
        m = re.search(r"MAX_TERMINAL_EXECUTIONS\s*=\s*(\d+)", txt)
        if m:
            caps["max_terminal_executions"] = int(m.group(1))
            caps["executions_source"] = exec_py
    except OSError:
        pass
    return caps


def configured_output_retention(home: str):
    """cron.output_retention from config.yaml, if the operator set one."""
    cfg = os.path.join(home, "config.yaml")
    try:
        txt = open(cfg, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    m = re.search(r"output_retention\s*:\s*(\d+)", txt)
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# corpus scan
# --------------------------------------------------------------------------
def classify_artifact(path: str) -> dict:
    """Classify one cron output artifact.

    The distinction that matters: does the file carry a failure marker that the
    agent actually emitted, or only the prompt template's echo of the literal?
    """
    try:
        txt = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return {"real_marker": False, "prompt_echo": False, "error_text": False,
                "traceback": False, "bytes": 0}
    resp_at = None
    m = RESPONSE_HEADER.search(txt)
    if m:
        resp_at = m.end()
    body = txt[resp_at:] if resp_at is not None else txt
    real = bool(MARKER_LINE.search(body))
    echo = (not real) and bool(MARKER_ANYWHERE.search(txt))
    return {
        "real_marker": real,
        "prompt_echo": echo,
        "error_text": bool(ERROR_LINE.search(body)),
        "traceback": bool(TRACEBACK.search(body)),
        "bytes": len(txt.encode("utf-8", "replace")),
    }


def scan_corpus(output_root: str) -> dict:
    """Walk the retained run-output corpus and classify every artifact."""
    jobs = {}
    if not os.path.isdir(output_root):
        return jobs
    for jid in sorted(os.listdir(output_root)):
        jdir = os.path.join(output_root, jid)
        if not os.path.isdir(jdir):
            continue
        files = sorted(f for f in os.listdir(jdir) if f.endswith(".md"))
        real = echo = err = tb = mentioned = 0
        oldest = newest = None
        for f in files:
            c = classify_artifact(os.path.join(jdir, f))
            real += 1 if c["real_marker"] else 0
            echo += 1 if c["prompt_echo"] else 0
            err += 1 if c["error_text"] else 0
            tb += 1 if c["traceback"] else 0
            mentioned += 1 if (c["real_marker"] or c["prompt_echo"]) else 0
            d = f[:10]
            oldest = d if oldest is None or d < oldest else oldest
            newest = d if newest is None or d > newest else newest
        jobs[jid] = {
            "retained": len(files),
            "real_marker": real,
            "prompt_echo_only": echo,
            "mentioned_marker": mentioned,
            "error_text": err,
            "traceback": tb,
            "oldest_retained": oldest,
            "newest_retained": newest,
        }
    return jobs


# --------------------------------------------------------------------------
# ledger
# --------------------------------------------------------------------------
def read_ledger(exec_db: str) -> dict:
    out = {"per_job": {}, "incidents": 0, "incident_state": {}, "global_rows": 0,
           "error": None}
    if not os.path.isfile(exec_db):
        out["error"] = "executions.db not found"
        return out
    try:
        con = sqlite3.connect(f"file:{exec_db}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        out["error"] = f"open failed: {exc}"
        return out
    try:
        out["global_rows"] = con.execute("select count(*) from executions").fetchone()[0]
        for r in con.execute(
            "select job_id, count(*) n, min(claimed_at) mn, max(claimed_at) mx,"
            " sum(status='completed') done, sum(status='failed') failed,"
            " sum(status='missed') missed, sum(status='cancelled') cancelled,"
            " sum(status='unknown') unk"
            " from executions group by job_id"
        ):
            out["per_job"][r["job_id"]] = {
                "observed": r["n"], "first_claim": r["mn"], "last_claim": r["mx"],
                "completed": r["done"], "failed": r["failed"], "missed": r["missed"],
                "cancelled": r["cancelled"], "unknown": r["unk"],
            }
        try:
            rows = con.execute(
                "select job_id, count(*) n, min(first_seen_at) mn, max(first_seen_at) mx,"
                " sum(state='resolved') resolved, sum(state='closed') closed,"
                " sum(state='detected') detected, sum(state='alerted') alerted"
                " from cron_incidents group by job_id"
            ).fetchall()
            for r in rows:
                out["per_job"].setdefault(r["job_id"], {})
                out["per_job"][r["job_id"]]["incidents"] = r["n"]
                out["per_job"][r["job_id"]]["first_incident"] = r["mn"]
                out["per_job"][r["job_id"]]["last_incident"] = r["mx"]
                out["per_job"][r["job_id"]]["inc_resolved"] = r["resolved"]
                out["per_job"][r["job_id"]]["inc_closed"] = r["closed"]
                out["per_job"][r["job_id"]]["inc_detected"] = r["detected"]
                out["per_job"][r["job_id"]]["inc_alerted"] = r["alerted"]
                out["incidents"] += r["n"]
            for r in con.execute("select state, count(*) n from cron_incidents group by 1"):
                out["incident_state"][r["state"]] = r["n"]
        except sqlite3.Error as exc:
            out["error"] = f"incidents query failed: {exc}"
    finally:
        con.close()
    return out


def load_jobs(home: str) -> list:
    p = os.path.join(home, "cron", "jobs.json")
    try:
        d = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(d, dict):
        for k in ("jobs", "data", "items"):
            if isinstance(d.get(k), list):
                return d[k]
        return []
    return d if isinstance(d, list) else []


def _parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# main audit
# --------------------------------------------------------------------------
def run_audit(home: str = DEFAULT_HOME, window_days: int = 45,
              now: datetime | None = None) -> dict:
    home = os.path.expanduser(home)
    now = now or datetime.now(CST)
    start = now - timedelta(days=window_days)
    end = now

    caps = read_retention_caps()
    cfg_ret = configured_output_retention(home)
    effective_keep = cfg_ret if cfg_ret is not None else caps.get("output_keep_per_job")

    corpus = scan_corpus(os.path.join(home, "cron", "output"))
    ledger = read_ledger(os.path.join(home, "cron", "executions.db"))
    jobs = load_jobs(home)

    rows = []
    for j in jobs:
        jid = j.get("id")
        name = j.get("name") or jid
        led = ledger["per_job"].get(jid, {})
        cor = corpus.get(jid, {})
        d_exp = expected_runs(j, start, end)
        d_obs = int(led.get("observed") or 0)
        d_ret = int(cor.get("retained") or 0)
        inc = int(led.get("incidents") or 0)
        first_inc = _parse_ts(led.get("first_incident"))
        oldest_ret = cor.get("oldest_retained")
        pruned_incident = bool(first_inc and oldest_ret and first_inc.strftime("%Y-%m-%d") < oldest_ret)
        # marker fidelity
        naive = int(cor.get("mentioned_marker", 0))
        real = int(cor.get("real_marker", 0))
        fp = (naive - real) / naive if naive else 0.0
        # ledger eviction: artifacts survive on disk while their ledger rows
        # were pruned away by a higher-frequency job's traffic.
        evicted = bool(d_obs and d_ret > d_obs)
        rows.append({
            "job_id": jid,
            "name": name,
            "enabled": j.get("enabled"),
            "D_expected": d_exp,
            "D_observed": d_obs,
            "D_retained": d_ret,
            "incidents": inc,
            "incidents_before_retained_window": inc if pruned_incident else 0,
            "first_incident": led.get("first_incident"),
            "oldest_retained_output": oldest_ret,
            "evidence_pruned": pruned_incident,
            "ledger_evicted": evicted,
            "naive_marker_count": naive,
            "real_marker_count": real,
            "marker_false_positive_rate": round(fp, 4),
            "evidence_text_artifacts": int(cor.get("error_text", 0)),
            "traceback_artifacts": int(cor.get("traceback", 0)),
        })

    # --- findings, deduplicated by (job_id, evidence) ----------------------
    findings = []
    seen = set()

    def add(kind, jid, name, evidence, detail):
        key = (jid, evidence)
        if key in seen:          # invariant: no two findings share job+evidence
            return
        seen.add(key)
        findings.append({"kind": kind, "job_id": jid, "name": name,
                         "evidence": evidence, "detail": detail})

    for r in rows:
        if r["evidence_pruned"]:
            add("evidence_pruned", r["job_id"], r["name"],
                f"incident@{r['first_incident']}<retained@{r['oldest_retained_output']}",
                f"{r['incidents']} incident(s) recorded from {r['first_incident']}, "
                f"but the oldest retained run output for this job is "
                f"{r['oldest_retained_output']} - the failure evidence was pruned "
                f"while the incident counter kept counting it")
        if r["D_observed"] and r["D_expected"] and r["D_observed"] < r["D_expected"]:
            add("ledger_undercount", r["job_id"], r["name"],
                f"observed={r['D_observed']}<expected={r['D_expected']}",
                f"schedule promised {r['D_expected']} runs in {window_days}d, ledger "
                f"retained only {r['D_observed']} execution rows")
        if r["ledger_evicted"]:
            add("ledger_evicted", r["job_id"], r["name"],
                f"retained={r['D_retained']}>observed={r['D_observed']}",
                f"{r['D_retained']} run artifacts survive on disk but only "
                f"{r['D_observed']} ledger rows remain - the global execution "
                f"ledger (cap {caps.get('max_terminal_executions')}) evicted this "
                f"job's rows under higher-frequency traffic, so the evidence is "
                f"orphaned from its own accounting")
        if r["D_retained"] and effective_keep and r["D_retained"] >= effective_keep:
            add("retention_saturated", r["job_id"], r["name"],
                f"retained={r['D_retained']}>=keep={effective_keep}",
                f"run-output retention is saturated; anything older is gone from "
                f"the audit corpus")
        if r["naive_marker_count"] and r["marker_false_positive_rate"] > 0.5:
            add("marker_false_positive", r["job_id"], r["name"],
                f"fp_rate={r['marker_false_positive_rate']}",
                f"grepping the marker literal flags {r['naive_marker_count']} "
                f"artifacts, only {r['real_marker_count']} are real failures "
                f"({r['naive_marker_count'] - r['real_marker_count']} are prompt echoes)")

    totals = {
        "jobs": len(rows),
        "D_expected": sum(r["D_expected"] for r in rows),
        "D_observed": sum(r["D_observed"] for r in rows),
        "D_retained": sum(r["D_retained"] for r in rows),
        "incidents": ledger.get("incidents", 0),
        "jobs_with_pruned_evidence": sum(1 for r in rows if r["evidence_pruned"]),
        "jobs_with_evicted_ledger_rows": sum(1 for r in rows if r["ledger_evicted"]),
        "total_real_markers": sum(r["real_marker_count"] for r in rows),
        "total_naive_markers": sum(r["naive_marker_count"] for r in rows),
        "findings": len(findings),
    }
    naive_total = totals["total_naive_markers"]
    totals["corpus_marker_false_positive_rate"] = (
        round((naive_total - totals["total_real_markers"]) / naive_total, 4)
        if naive_total else 0.0)

    return {
        "generated_at": now.isoformat(),
        "window_days": window_days,
        "window_start": start.isoformat(),
        "home": home,
        "retention_caps": caps,
        "configured_output_retention": cfg_ret,
        "effective_output_keep": effective_keep,
        "ledger_error": ledger.get("error"),
        "ledger_global_rows": ledger.get("global_rows"),
        "incident_state": ledger.get("incident_state", {}),
        "totals": totals,
        "rows": rows,
        "findings": findings,
    }


def render(res: dict) -> str:
    t = res["totals"]
    caps = res["retention_caps"]
    L = []
    L.append("=" * 78)
    L.append("AUDIT-CORPUS DENOMINATOR AUDIT")
    L.append(f"generated_at={res['generated_at']}  window={res['window_days']}d")
    L.append("=" * 78)
    L.append(f"retention caps (read from source): output_keep_per_job="
             f"{caps.get('output_keep_per_job')} "
             f"max_terminal_executions={caps.get('max_terminal_executions')}")
    if res.get("configured_output_retention") is not None:
        L.append(f"  operator override cron.output_retention="
                 f"{res['configured_output_retention']}")
    L.append(f"ledger global execution rows = {res.get('ledger_global_rows')}"
             f"   incidents = {t['incidents']}  states={res.get('incident_state')}")
    L.append("")
    L.append(f"DENOMINATORS  expected={t['D_expected']}  observed={t['D_observed']}"
             f"  retained={t['D_retained']}")
    L.append(f"jobs with incidents older than the retained corpus = "
             f"{t['jobs_with_pruned_evidence']}/{t['jobs']}")
    L.append(f"jobs whose ledger rows were evicted under high-frequency traffic = "
             f"{t['jobs_with_evicted_ledger_rows']}/{t['jobs']}")
    L.append(f"marker fidelity: naive={t['total_naive_markers']} "
             f"real={t['total_real_markers']} "
             f"false_positive_rate={t['corpus_marker_false_positive_rate']}")
    L.append("")
    L.append("-" * 78)
    hdr = (f"{'job':<26}{'exp':>5}{'obs':>5}{'ret':>5}{'inc':>5}{'fp':>7}  pruned")
    L.append(hdr)
    L.append("-" * 78)
    for r in sorted(res["rows"], key=lambda x: -x["D_expected"]):
        L.append(f"{str(r['name'])[:25]:<26}{r['D_expected']:>5}{r['D_observed']:>5}"
                 f"{r['D_retained']:>5}{r['incidents']:>5}"
                 f"{r['marker_false_positive_rate']:>7.2f}"
                 f"  {'YES' if r['evidence_pruned'] else '-'}")
    L.append("-" * 78)
    L.append(f"FINDINGS ({len(res['findings'])})")
    for i, f in enumerate(res["findings"], 1):
        L.append(f"{i:>3}. [{f['kind']}] {f['name']}")
        L.append(f"     evidence: {f['evidence']}")
        L.append(f"     {f['detail']}")
    L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit-corpus denominator audit")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--window", type=int, default=45, help="audit window in days")
    ap.add_argument("--root", default=DEFAULT_HOME, help="hermes home override")
    ap.add_argument("--out", default=None, help="write report to this path")
    a = ap.parse_args(argv)
    res = run_audit(home=a.root, window_days=a.window)
    text = json.dumps(res, ensure_ascii=False, indent=2) if a.json else render(res)
    if a.out:
        atomic_write(a.out, text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
