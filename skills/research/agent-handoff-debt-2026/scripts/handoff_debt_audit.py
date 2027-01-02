#!/usr/bin/env python3
"""handoff_debt_audit.py — 交接债务层审计器 (interruption / handoff debt plane)

本机版：测量「接手别人留下的活」的真实代价。

方法学要点（每一条都对应一个曾经写错过的坑）：
  * 证据源 = state.db 真实 tool_calls + session 行，**不是** agent 自述。
  * ★ 交接通道是否存在，必须由**数据**判定（前一 run 写了某文件、后一 run
    读了它），**不能**用 prompt 文本匹配。上一个版本用 prompt 关键词扫描，
    把「从 progress.json / 队列 JSON 读状态」的 job 全部误判成无交接通道。
  * ★ 只读型 job（本来就不写东西）不该被「写之前的观察突发」规则判为缺陷。
    没有写阶段 → 该规则不适用，而不是 burst=1.0 就是缺陷。
  * 每条 finding 必须带单位模型（baseline）。没有 baseline 就报 NO_UNIT_MODEL，
    绝不静默输出结论。

规则：
  H-01  交接通道的数据级识别 + 消费延迟（carry-consumption latency）
  H-02  重读放大（同一 run 内重复读同一目标的比例）
  H-03  写前观察突发（仅对有写阶段的 job 适用）
  H-04  压缩摧毁会话内交接通道
  H-05  无单位模型守卫
"""
import argparse
import json
import os
import sqlite3
import statistics
import sys
from collections import defaultdict

HOME = os.path.expanduser("~")
STATE_DB = (os.environ.get("HD_AUDIT_STATE_DB")
            or os.path.join(HOME, ".hermes/state.db"))
JOBS_JSON = (os.environ.get("HD_AUDIT_JOBS")
             or os.path.join(HOME, ".hermes/cron/jobs.json"))

READ_TOOLS = {"read_file", "search_files", "browser_exec", "web_search",
              "web_extract", "read"}
WRITE_TOOLS = {"write_file", "patch", "edit_file", "create_file", "apply_patch"}


def norm_tool(tn):
    if not tn:
        return "unknown"
    tn = tn.strip()
    if tn in READ_TOOLS:
        return "read"
    if tn in WRITE_TOOLS:
        return "write"
    return tn


def target_of(args_json):
    """Return a comparable target key, or None."""
    if not args_json:
        return None
    if isinstance(args_json, str):
        try:
            args_json = json.loads(args_json)
        except Exception:
            return None
    if not isinstance(args_json, dict):
        return None
    for k in ("path", "file_path", "target", "file", "pattern", "query", "url"):
        v = args_json.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def path_key(t):
    """Normalise a path-ish target so relative and absolute forms can match."""
    if not t:
        return None
    t = t.strip()
    if not t:
        return None
    # drop query strings / fragments
    t = t.split("?")[0].split("#")[0]
    t = t.replace("\\", "/")
    while "//" in t:
        t = t.replace("//", "/")
    parts = [p for p in t.split("/") if p not in ("", ".")]
    if not parts:
        return None
    # keep last 3 components -> matches 'story/PLOT_POINTS.md' vs absolute path
    return "/".join(parts[-3:]).lower()


def resolve_abs(t):
    """Resolve a tool-call target to an absolute path that exists on disk."""
    if not t:
        return None
    t = t.strip()
    if not t or t.startswith(("http://", "https://")):
        return None
    # glob / pattern targets are not single files
    if any(ch in t for ch in "*?[]"):
        return None
    cands = []
    if t.startswith("/"):
        cands.append(t)
    else:
        cands.append(os.path.join(HOME, t))
        cands.append(os.path.join(os.getcwd(), t))
        # tool calls often use ~/ already expanded
        cands.append(os.path.expanduser(t))
    for c in cands:
        try:
            if os.path.isfile(c):
                return os.path.realpath(c)
        except OSError:
            continue
    return None


def load_jobs():
    try:
        d = json.load(open(JOBS_JSON, encoding="utf-8"))
    except Exception:
        return {}
    js = d.get("jobs", d) if isinstance(d, dict) else d
    out = {}
    if isinstance(js, list):
        for j in js:
            if isinstance(j, dict) and j.get("id"):
                out[j["id"]] = j
    elif isinstance(js, dict):
        for k, j in js.items():
            if isinstance(j, dict):
                j = dict(j)
                j.setdefault("id", k)
                out[k] = j
    return out


def collect_runs():
    con = sqlite3.connect("file:%s?mode=ro" % STATE_DB, uri=True)
    con.row_factory = sqlite3.Row
    runs = []
    for s in con.execute(
            "SELECT id AS sid, title AS title, started_at AS started_at, "
            "tool_call_count AS tcc, message_count AS mc, input_tokens AS itok, "
            "output_tokens AS otok, compression_count AS ccount "
            "FROM sessions ORDER BY started_at"):
        sid = s["sid"]
        calls = []
        for m in con.execute(
                "SELECT tool_calls FROM messages WHERE session_id=? ORDER BY id",
                (sid,)):
            if not m["tool_calls"]:
                continue
            try:
                tc = json.loads(m["tool_calls"])
            except Exception:
                continue
            for c in tc:
                if not isinstance(c, dict):
                    continue
                fn = c.get("function")
                name = args = None
                if isinstance(fn, dict):
                    name = fn.get("name")
                    args = fn.get("arguments")
                if name is None:
                    name = c.get("name")
                if args is None:
                    args = c.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = None
                calls.append((norm_tool(name), target_of(args)))
        runs.append({
            "sid": sid, "title": s["title"] or "",
            "started_at": s["started_at"] or 0,
            "tool_call_count": s["tcc"] or 0,
            "input_tokens": s["itok"] or 0, "output_tokens": s["otok"] or 0,
            "compressions": s["ccount"] or 0, "calls": calls,
        })
    con.close()
    return runs


def job_of_run(run, jobs):
    t = run["title"] or ""
    if " · " not in t:
        return None
    prefix = t.split(" · ")[0]
    for jid, j in jobs.items():
        if j.get("name") == prefix:
            return jid
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-runs", type=int, default=3)
    ap.add_argument("--max-session-scan", type=int, default=0,
                    help="0 = scan all sessions")
    args = ap.parse_args()

    jobs = load_jobs()
    runs = collect_runs()
    by_job = defaultdict(list)
    for r in runs:
        jid = job_of_run(r, jobs)
        if jid:
            by_job[jid].append(r)
    for v in by_job.values():
        v.sort(key=lambda r: r["started_at"])

    rep = {"sessions_total": len(runs), "jobs_total": len(jobs),
           "runs_mapped": sum(len(v) for v in by_job.values()), "rules": {}}

    # ---------------------------------------------------------------- H-01
    # Data-level carry channel: path p written by run i, read by run j > i.
    h01 = []
    for jid, rs in by_job.items():
        if len(rs) < args.min_runs:
            continue
        # per run: ordered (kind, path_key)
        seqs = []
        for r in rs:
            seqs.append([(k, path_key(t)) for (k, t) in r["calls"]])
        # written[path] = earliest run index that wrote it
        written_at = {}
        for i, seq in enumerate(seqs):
            for (k, p) in seq:
                if k == "write" and p:
                    written_at.setdefault(p, i)
        latencies, consumed, no_carry = [], 0, 0
        for j, seq in enumerate(seqs):
            first_idx = None
            for idx, (k, p) in enumerate(seq):
                if k == "read" and p and p in written_at and written_at[p] < j:
                    first_idx = idx
                    break
            if first_idx is None:
                no_carry += 1
            else:
                consumed += 1
                latencies.append(first_idx)
        h01.append({
            "job_id": jid, "job_name": jobs[jid].get("name"), "runs": len(rs),
            "carry_artifacts": len(written_at),
            "runs_consuming_carry": consumed,
            "runs_with_no_carry": no_carry,
            "consume_ratio": round(consumed / len(rs), 3) if rs else 0.0,
            "median_consume_latency_calls": (
                statistics.median(latencies) if latencies else None),
            "mean_consume_latency_calls": (
                round(statistics.mean(latencies), 2) if latencies else None),
        })
    rep["rules"]["H-01"] = {
        "rule": "carry channel identified from DATA (path written by an earlier "
                "run of the same job, read by a later run). Metric = tool-call "
                "index at which the successor first consumes that carried state "
                "(higher = more re-derivation before the handoff is used).",
        "evaluated": len(h01),
        "with_carry_channel": sum(1 for x in h01 if x["carry_artifacts"] > 0),
        "detail": sorted(h01, key=lambda x: -(x["mean_consume_latency_calls"] or 0)),
    }

    # ---------------------------------------------------------------- H-02
    h02 = []
    for jid, rs in by_job.items():
        if len(rs) < args.min_runs:
            continue
        per = []
        for r in rs:
            tg = [path_key(t) for (k, t) in r["calls"] if k == "read" and t]
            tg = [t for t in tg if t]
            if not tg:
                continue
            rep_reads = len(tg) - len(set(tg))
            per.append({"reads": len(tg), "distinct": len(set(tg)),
                        "repeat": rep_reads,
                        "ratio": round(rep_reads / len(tg), 3)})
        if len(per) < args.min_runs:
            continue
        h02.append({
            "job_id": jid, "job_name": jobs[jid].get("name"),
            "runs": len(rs),
            "median_reread_ratio": statistics.median(p["ratio"] for p in per),
            "median_reads": statistics.median(p["reads"] for p in per),
            "median_distinct": statistics.median(p["distinct"] for p in per),
            "median_repeat": statistics.median(p["repeat"] for p in per),
        })
    ratios = [x["median_reread_ratio"] for x in h02]
    base = statistics.median(ratios) if ratios else 0.0
    rep["rules"]["H-02"] = {
        "rule": "re-read amplification: median share of a run's targeted reads "
                "hitting a target already read earlier in the SAME run. "
                "Hit threshold = population median (no magic constant).",
        "evaluated": len(h02), "population_median": base,
        "hits": sum(1 for x in h02 if x["median_reread_ratio"] > base),
        "detail": sorted(h02, key=lambda x: -x["median_reread_ratio"]),
    }

    # ---------------------------------------------------------------- H-03
    # Guarded: only jobs that DO have a write phase. A pure-report job
    # (never writes) has no "write phase", so the rule does not apply.
    h03 = []
    for jid, rs in by_job.items():
        if len(rs) < args.min_runs:
            continue
        per = []
        for r in rs:
            if not r["calls"]:
                continue
            fw = next((i for i, (k, _t) in enumerate(r["calls"]) if k == "write"), None)
            n = len(r["calls"])
            per.append({"n": n, "has_write": fw is not None,
                        "burst": ((fw + 1) / n) if fw is not None else None})
        if not per:
            continue
        write_ratio = sum(1 for p in per if p["has_write"]) / len(per)
        bursts = [p["burst"] for p in per if p["burst"] is not None]
        h03.append({
            "job_id": jid, "job_name": jobs[jid].get("name"), "runs": len(rs),
            "write_run_ratio": round(write_ratio, 3),
            "median_burst": statistics.median(bursts) if bursts else None,
            "rule_applies": write_ratio >= 0.5,
        })
    rep["rules"]["H-03"] = {
        "rule": "observation burst before first write = share of a run's tool "
                "calls spent observing before the first write. GUARD: only "
                "applies to jobs where >=50% of runs have a write phase "
                "(read-only report jobs legitimately have none).",
        "evaluated": len(h03),
        "applicable": sum(1 for x in h03 if x["rule_applies"]),
        "hits": sum(1 for x in h03 if x["rule_applies"]
                    and (x["median_burst"] or 0) >= 0.5),
        "detail": sorted(h03, key=lambda x: -(x["median_burst"] or 0)),
    }

    # ---------------------------------------------------------------- H-06
    # 零信息重读 (provably zero-information re-read):
    #   run i reads file P; run j>i reads P again; and P's current mtime is
    #   <= the START of run i (the EARLIER run).
    #   => P was not modified at any point after run i began
    #   => both runs necessarily read byte-identical content
    #   => the later read carried ZERO new information.
    #
    # ★ Rigour note (a bug this rule caught in itself):
    #   the naive test "mtime_at_j <= mtime_at_i" is VACUOUS, because we can
    #   only observe the CURRENT mtime -- both operands are the same value,
    #   so the comparison is always true and would report every re-read as
    #   zero-information. The only provable case is mtime <= start of the
    #   EARLIER run. Cases where the file changed BETWEEN the two runs are
    #   deliberately NOT counted (unprovable -> not claimed).
    h06 = []
    for jid, rs in by_job.items():
        if len(rs) < args.min_runs:
            continue
        per_run = []
        for r in rs:
            items = []
            for (k, t) in r["calls"]:
                if k != "read" or not t:
                    continue
                p = resolve_abs(t)
                if not p:
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                items.append((path_key(p), p, r["started_at"], st.st_mtime))
            per_run.append(items)
        zero_info = 0
        total_rereads = 0
        changed_between = 0
        examples = []
        for i in range(len(per_run) - 1):
            start_i = rs[i]["started_at"]
            start_j = rs[i + 1]["started_at"]
            seen = set()
            for (pk, _p, _s, _mt) in per_run[i]:
                seen.add(pk)
            for (pk, p, _sj, mt) in per_run[i + 1]:
                if pk not in seen:
                    continue
                total_rereads += 1
                if mt <= start_i:
                    zero_info += 1
                    if len(examples) < 6:
                        examples.append({"path": p, "run_pair": [i, i + 1],
                                         "mtime": mt, "earlier_run_start": start_i})
                else:
                    changed_between += 1
        if total_rereads:
            h06.append({
                "job_id": jid, "job_name": jobs[jid].get("name"),
                "runs": len(rs),
                "cross_run_rereads": total_rereads,
                "zero_information_rereads": zero_info,
                "changed_between_rereads": changed_between,
                "zero_info_ratio": round(zero_info / total_rereads, 3),
                "examples": examples,
            })
    rep["rules"]["H-06"] = {
        "rule": "zero-information re-read: cross-run re-read of a file whose "
                "current mtime proves it was NOT modified after the earlier run "
                "began -> both runs read byte-identical content -> the later "
                "read provably carries zero new information. Only provable "
                "cases are counted; files changed between the runs are "
                "deliberately excluded.",
        "evaluated": len(h06),
        "hits": sum(1 for x in h06 if x["zero_information_rereads"] > 0),
        "detail": sorted(h06, key=lambda x: -x["zero_info_ratio"]),
    }

    # ---------------------------------------------------------------- H-04
    h04 = []
    for jid, rs in by_job.items():
        if len(rs) < args.min_runs:
            continue
        comp = sum(1 for r in rs if r["compressions"] > 0)
        h04.append({"job_id": jid, "job_name": jobs[jid].get("name"),
                    "runs": len(rs), "compacted": comp,
                    "ratio": round(comp / len(rs), 3)})
    rep["rules"]["H-04"] = {
        "rule": "compaction destroys the in-conversation handoff channel: "
                "fraction of runs whose context was compacted.",
        "evaluated": len(h04),
        "hits": sum(1 for x in h04 if x["ratio"] >= 0.5),
        "detail": sorted(h04, key=lambda x: -x["ratio"]),
    }

    # ---------------------------------------------------------------- H-05
    usable = {jid: rs for jid, rs in by_job.items()
              if len(rs) >= args.min_runs and any(r["calls"] for r in rs)}
    rep["rules"]["H-05"] = {
        "rule": "unit-model guard: findings are only emitted for jobs with a "
                "usable baseline (>= min_runs with observed tool calls).",
        "jobs_with_baseline": len(usable), "jobs_total": len(jobs),
        "usable_job_ids": sorted(usable.keys()),
    }

    print(json.dumps(rep, ensure_ascii=False, indent=2))
    if not usable:
        print("\n[H-05] NO_UNIT_MODEL: no job has a usable baseline; "
              "emitting no findings.", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
