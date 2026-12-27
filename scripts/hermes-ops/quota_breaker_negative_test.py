#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""quota_circuit_breaker 负控测试（2026-12-27）

验证两处修复：
  A) HEAVY_JOBS 覆盖 agent 型全集（漏列 → 熔断期撞 429 白费）
  B) 暂停重任务**独立于是否切换模型**（旧逻辑：已在备模型时永不暂停）

所有 cron 操作（pause/resume/set_primary/load_state/save_state）都被 mock，
**不触碰真实 jobs.json，也不改真实 config.yaml**。
"""
import contextlib
import importlib.util
import io
import json
import sys

SCRIPT = "/home/saber/.hermes/scripts/quota_circuit_breaker.py"
spec = importlib.util.spec_from_file_location("qcb", SCRIPT)
qcb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qcb)

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ((" | " + detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def make_env(state, paused_ids, in_backup, verdict="quota"):
    """装一套 mock 环境。返回 calls 字典。"""
    calls = {"paused": [], "resumed": [], "set_model": [], "saved": None}
    qcb.job_paused = lambda jid: jid in paused_ids
    qcb.pause = lambda jid: (calls["paused"].append(jid), True)[1]
    qcb.resume = lambda jid: (calls["resumed"].append(jid), True)[1]
    qcb.set_primary = lambda m: (
        calls["set_model"].append(m),
        (True, "已切换到 %s（回读确认）" % m),
    )[1]
    qcb.current_primary = lambda: (qcb.BACKUP_MODEL if in_backup else qcb.PRIMARY_MODEL)
    qcb.probe_primary = lambda key, model: (verdict, "mock 探测结果")
    qcb.read_key = lambda: "mock-key"
    qcb.load_state = lambda: dict(state)
    qcb.save_state = lambda st: calls.__setitem__("saved", dict(st))
    qcb.PROBE_MIN_INTERVAL = 0  # 关掉限流
    return calls


def run(state, paused_ids, in_backup, verdict="quota"):
    calls = make_env(state, paused_ids, in_backup, verdict)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        qcb.main()
    return calls, buf.getvalue()


# ---------------------------------------------------------------- A. 名单覆盖
print("=== A. HEAVY_JOBS 覆盖 agent 型全集 ===")
jobs = json.load(open("/home/saber/.hermes/cron/jobs.json"))
jl = jobs if isinstance(jobs, list) else jobs.get("jobs", jobs)
if isinstance(jl, dict):
    jl = list(jl.values())
agent = {j["id"] for j in jl if not j.get("no_agent")}
heavy = set(qcb.HEAVY_JOBS)
check("agent 型全集全部在 HEAVY_JOBS 里", agent <= heavy,
      "漏列=" + str(sorted(agent - heavy)))
check("HEAVY_JOBS 没有多列非 agent 型任务", not (heavy - agent),
      "多列=" + str(sorted(heavy - agent)))
check("本次补入的 4 个 id 都在名单里",
      {"b29c9543a141", "f8a780d9a09c", "0f5beb5eb306", "0a7843dc81c7"} <= heavy)
check("名单无重复", len(qcb.HEAVY_JOBS) == len(heavy))

BASE = {"mode": "primary", "fail_streak": 0, "recover_streak": 0,
        "last_probe": 0, "paused_jobs": []}

print("\n=== B1. 已在备模型 + 配额耗尽 → 仍须暂停未暂停的重任务（旧逻辑在此漏） ===")
st = dict(BASE, mode="backup", fail_streak=2)
calls, out = run(st, paused_ids=set(), in_backup=True)
check("未被暂停的重任务都被暂停了",
      set(calls["paused"]) == set(qcb.HEAVY_JOBS),
      "实际暂停=%d/%d" % (len(calls["paused"]), len(qcb.HEAVY_JOBS)))
check("已暂停的不重复暂停", len(calls["paused"]) == len(set(calls["paused"])))
check("已在备模型时不重复切模型", calls["set_model"] == [])
check("输出说「已在备模型」而非谎称刚切换",
      "备模型" in out and "已切换到" not in out, out.strip().split("\n")[0][:90])

print("\n=== B2. 主模型上 + 配额耗尽 → 切模型 + 暂停全部 ===")
st = dict(BASE, fail_streak=2)
calls, out = run(st, paused_ids=set(), in_backup=False)
check("切到了备模型", calls["set_model"] == [qcb.BACKUP_MODEL], str(calls["set_model"]))
check("暂停了全部重任务", set(calls["paused"]) == set(qcb.HEAVY_JOBS))
check("状态落到 backup 模式", (calls.get("saved") or {}).get("mode") == "backup")

print("\n=== B3. 全部已暂停 → 不重复暂停，且保留历史 paused_jobs ===")
st = dict(BASE, mode="backup", fail_streak=3, paused_jobs=["4d64c92af127"])
calls, out = run(st, paused_ids=set(qcb.HEAVY_JOBS), in_backup=True)
check("没有重复 pause", calls["paused"] == [])
saved = calls.get("saved") or {}
check("paused_jobs 历史被保留（不丢）",
      "4d64c92af127" in saved.get("paused_jobs", []),
      str(saved.get("paused_jobs"))[:90])

print("\n=== B4. 恢复路径 → resume 全量 HEAVY_JOBS（不只状态文件那批） ===")
st = dict(BASE, mode="backup", recover_streak=2)
calls, out = run(st, paused_ids=set(qcb.HEAVY_JOBS), in_backup=True, verdict="ok")
check("切回主模型", calls["set_model"] == [qcb.PRIMARY_MODEL], str(calls["set_model"]))
check("恢复全量 HEAVY_JOBS（8个），不依赖 paused_jobs",
      set(calls["resumed"]) == set(qcb.HEAVY_JOBS),
      "实际=%d" % len(calls["resumed"]))
check("恢复后状态回 primary", (calls.get("saved") or {}).get("mode") == "primary")

print("\n=== B5. 常态正常 + 已在主模型 → 静默（不刷屏） ===")
st = dict(BASE, recover_streak=5)
calls, out = run(st, paused_ids=set(), in_backup=False, verdict="ok")
check("stdout 为空（no-agent cron 不推送）", out.strip() == "", repr(out[:60]))

print("\n=== B6. 瞬时异常（DNS 抖动）→ 不切换、不暂停 ===")
st = dict(BASE, fail_streak=1)
calls, out = run(st, paused_ids=set(), in_backup=False, verdict="transient")
check("不切模型", calls["set_model"] == [])
check("不暂停任何 job", calls["paused"] == [])

print("\n" + "=" * 52)
if FAILS:
    print("负控测试失败 %d 项:" % len(FAILS))
    for f in FAILS:
        print("   - " + f)
    sys.exit(1)
print("负控测试全部通过")
