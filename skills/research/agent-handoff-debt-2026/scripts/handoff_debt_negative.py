#!/usr/bin/env python3
"""handoff_debt_negative.py — 负控脚本 for handoff_debt_audit.py

负控的规则：先构造反例，再确认真实安装已知阳性，最后变异真实数据。
三类全过才算审计器可信。

N-01  构造反例：文件在两次 run 之间被修改 -> 绝不能算「零信息重读」
N-02  构造反例：文件在早先 run 开始之后才被创建 -> 绝不能算零信息
N-03  构造阳性：文件从未被修改 -> 必须被算作零信息重读
N-04  真实安装阳性：本机真实存在的零信息重读样本必须被 H-06 命中
N-05  变异真实数据：把「早先 run 开始时间」改到文件 mtime 之后 ->
      该样本必须从命中集合里消失（证明规则不是恒真）
N-06  H-03 守卫：只读型 job（无写阶段）不得被判为 observation burst 缺陷
N-07  H-01 数据级通道：只改 prompt 文本不得改变 H-01 判定（证明判定来自数据）
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

HOME = os.path.expanduser("~")
AUDIT = os.path.join(HOME, ".hermes/scripts/handoff_debt_audit.py")
STATE_DB = os.path.join(HOME, ".hermes/state.db")
JOBS_JSON = os.path.join(HOME, ".hermes/cron/jobs.json")

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("%-8s %-6s %s" % ("PASS" if ok else "FAIL", name, detail))


def run_audit(env_overrides=None, db=None, jobs=None):
    env = dict(os.environ)
    if db:
        env["HD_AUDIT_STATE_DB"] = db
    if jobs:
        env["HD_AUDIT_JOBS"] = jobs
    if env_overrides:
        env.update(env_overrides)
    p = subprocess.run([sys.executable, AUDIT], capture_output=True, text=True,
                       env=env, timeout=600)
    try:
        return json.loads(p.stdout), p.returncode
    except Exception:
        return {"_raw": p.stdout, "_err": p.stderr}, p.returncode


def make_fixture(tmp, files_spec):
    """Create a fake HOME-like dir with files; return {name: mtime}."""
    out = {}
    for name, mtime in files_spec.items():
        p = os.path.join(tmp, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("x" * 10)
        os.utime(p, (mtime, mtime))
        out[name] = p
    return out


def build_fake_db(path, rows):
    """rows: list of (sid, title, started_at, tool_calls_json)"""
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sessions (id TEXT, title TEXT, started_at INTEGER, "
                "tool_call_count INTEGER, message_count INTEGER, input_tokens INTEGER, "
                "output_tokens INTEGER, compression_count INTEGER)")
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                "tool_calls TEXT)")
    mid = 0
    for sid, title, st, tc in rows:
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?)",
                    (sid, title, st, 5, 5, 100, 50, 0))
        mid += 1
        con.execute("INSERT INTO messages VALUES (?,?,?)", (mid, sid, json.dumps(tc)))
    con.commit()
    con.close()


def call(name, path):
    return {"function": {"name": name, "arguments": json.dumps({"path": path})}}


def main():
    tmp = tempfile.mkdtemp(prefix="hd_neg_")
    try:
        # -------------------------------------------------- N-01 / N-03
        base = 1_700_000_000
        # file A: never modified -> zero-info candidate
        fa = make_fixture(tmp, {"a/never.txt": base - 5000})
        # file B: modified between run1 and run2 -> NOT provable
        fb = make_fixture(tmp, {"b/changed.txt": base - 5000})
        later = base + 1000
        os.utime(fb["b/changed.txt"], (later, later))

        db = os.path.join(tmp, "state.db")
        build_fake_db(db, [
            ("s1", "JOBX · t1", base,
             [call("read_file", fa["a/never.txt"]), call("read_file", fb["b/changed.txt"])]),
            ("s2", "JOBX · t2", base + 500,
             [call("read_file", fa["a/never.txt"]), call("read_file", fb["b/changed.txt"])]),
            ("s3", "JOBX · t3", base + 900,
             [call("read_file", fa["a/never.txt"])]),
        ])
        jobs = os.path.join(tmp, "jobs.json")
        with open(jobs, "w") as f:
            json.dump({"jobs": [{"id": "jx", "name": "JOBX", "prompt": "",
                                 "enabled": True}]}, f)

        rep, rc = run_audit({"HD_AUDIT_STATE_DB": db, "HD_AUDIT_JOBS": jobs})
        h06 = rep["rules"]["H-06"]
        det = h06["detail"]
        ex = det[0]["examples"] if det else []
        # which files were counted?
        counted_paths = {e["path"] for e in ex}
        changed_path = fb["b/changed.txt"]
        never_path = fa["a/never.txt"]
        # N-03: never-modified file MUST be counted
        n03 = any("never.txt" in p for p in counted_paths) or \
            det[0]["zero_information_rereads"] >= 1
        check("N-03", n03,
              "zero_info=%s examples=%s" % (det[0]["zero_information_rereads"] if det else None,
                                            [os.path.basename(p) for p in counted_paths]))
        # N-01: changed file MUST NOT be counted
        n01 = not any("changed.txt" in p for p in counted_paths)
        check("N-01", n01,
              "changed_between=%s" % (det[0].get("changed_between_rereads") if det else None))

        # -------------------------------------------------- N-02
        # file created AFTER the earlier run started -> not provable
        tmp2 = tempfile.mkdtemp(prefix="hd_neg2_")
        fc = make_fixture(tmp2, {"c/late.txt": base + 100})   # created after run1
        db2 = os.path.join(tmp2, "state.db")
        build_fake_db(db2, [
            ("s1", "JOBY · t1", base,
             [call("read_file", fc["c/late.txt"])]),
            ("s2", "JOBY · t2", base + 500,
             [call("read_file", fc["c/late.txt"])]),
        ])
        jobs2 = os.path.join(tmp2, "jobs.json")
        with open(jobs2, "w") as f:
            json.dump({"jobs": [{"id": "jy", "name": "JOBY", "prompt": ""}]}, f)
        rep2, _ = run_audit({"HD_AUDIT_STATE_DB": db2, "HD_AUDIT_JOBS": jobs2})
        d2 = rep2["rules"]["H-06"]["detail"]
        z2 = d2[0]["zero_information_rereads"] if d2 else 0
        check("N-02", z2 == 0,
              "file created after earlier run started -> zero_info=%s (expect 0)" % z2)

        # -------------------------------------------------- N-05
        # mutate: make the earlier run start AFTER the file mtime -> the
        # zero-info claim must DISAPPEAR (proves the rule is not恒真)
        db3 = os.path.join(tmp, "state_mut.db")
        build_fake_db(db3, [
            ("s1", "JOBX · t1", base + 100000,     # <<< later than file mtime
             [call("read_file", fa["a/never.txt"])]),
            ("s2", "JOBX · t2", base + 100500,
             [call("read_file", fa["a/never.txt"])]),
        ])
        rep3, _ = run_audit({"HD_AUDIT_STATE_DB": db3, "HD_AUDIT_JOBS": jobs})
        d3 = rep3["rules"]["H-06"]["detail"]
        z3 = d3[0]["zero_information_rereads"] if d3 else 0
        check("N-05", z3 == 0,
              "mutated earlier-run-start -> zero_info=%s (expect 0)" % z3)

        # -------------------------------------------------- N-04
        repR, _ = run_audit()
        dR = repR["rules"]["H-06"]["detail"]
        real_hits = [x for x in dR if x["zero_information_rereads"] > 0]
        check("N-04", len(real_hits) > 0,
              "real machine zero-info re-read jobs=%d" % len(real_hits))

        # -------------------------------------------------- N-06
        # H-03 guard: a job with NO write phase must not be flagged
        db4 = os.path.join(tmp, "state_ro.db")
        build_fake_db(db4, [
            ("s1", "RO · t1", base, [call("read_file", fa["a/never.txt"])]),
            ("s2", "RO · t2", base + 500, [call("read_file", fa["a/never.txt"])]),
            ("s3", "RO · t3", base + 900, [call("read_file", fa["a/never.txt"])]),
        ])
        jobs4 = os.path.join(tmp, "jobs_ro.json")
        with open(jobs4, "w") as f:
            json.dump({"jobs": [{"id": "jr", "name": "RO", "prompt": ""}]}, f)
        rep4, _ = run_audit({"HD_AUDIT_STATE_DB": db4, "HD_AUDIT_JOBS": jobs4})
        h03 = rep4["rules"]["H-03"]
        check("N-06", h03["applicable"] == 0 and h03["hits"] == 0,
              "read-only job: applicable=%s hits=%s (expect 0/0)"
              % (h03["applicable"], h03["hits"]))

        # -------------------------------------------------- N-07
        # H-01 must be data-driven: changing ONLY the prompt text cannot
        # change the H-01 verdict.
        rep5, _ = run_audit({"HD_AUDIT_STATE_DB": db, "HD_AUDIT_JOBS": jobs})
        h01a = rep5["rules"]["H-01"]["detail"]
        jobs_b = os.path.join(tmp, "jobs_prompt.json")
        with open(jobs_b, "w") as f:
            json.dump({"jobs": [{"id": "jx", "name": "JOBX",
                                 "prompt": "请读取上次的状态并继续 上一轮 progress.json 状态文件"}]},
                      f)
        rep6, _ = run_audit({"HD_AUDIT_STATE_DB": db, "HD_AUDIT_JOBS": jobs_b})
        h01b = rep6["rules"]["H-01"]["detail"]
        same = (h01a[0]["carry_artifacts"] == h01b[0]["carry_artifacts"] and
                h01a[0]["runs_consuming_carry"] == h01b[0]["runs_consuming_carry"])
        check("N-07", same,
              "carry_artifacts %s vs %s after prompt-only change"
              % (h01a[0]["carry_artifacts"], h01b[0]["carry_artifacts"]))

        shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    npass = sum(1 for _n, ok, _d in RESULTS if ok)
    nfail = len(RESULTS) - npass
    print("\n%d/%d PASS" % (npass, len(RESULTS)))
    if nfail:
        print("FAILED: %s" % [n for n, ok, _d in RESULTS if not ok])
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
