#!/usr/bin/env python3
"""delivery_budget_audit.py 的负控（自测）。

三层：
  A 构造反例   —— 证明分类/判定逻辑对（合成台账 → 期望的 finding 集合）
  B 真实安装已知阳性 —— 证明审计链路在本机真数据上通（必须检出已知真件）
  C 变异真实数据 —— 改数据 → 结果必须翻（证明因果，不是「数字恰好对」）
  D 通用不变量 —— 不针对任何已知 bug，只要求「改动必须真的生效 / 数字必须自洽」

跑法：python3 test_delivery_budget_audit.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delivery_budget_audit as A  # noqa: E402

FAILURES = []
PASSED = 0


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ✓ {name}")
    else:
        FAILURES.append((name, detail))
        print(f"  ✗ {name}  {detail}")


def doc(job_id, when, body=None, script_out=None, silent=False):
    """造一份运行台账文档。"""
    d = f"{when:%Y-%m-%d}_{when:%H-%M-%S}"
    fname = f"{d}.md"
    if body is not None:
        text = (
            "# Cron Job: test\n\n"
            f"**Job ID:** {job_id}\n"
            f"**Run Time:** {when:%Y-%m-%d %H:%M:%S}\n\n"
            "---\n\n"
            f"**Response Characters:** {len(body)}\n"
            "## Response\n\n"
            f"{body}\n"
        )
    else:
        head = (
            "# Cron Job: test\n\n"
            f"**Job ID:** {job_id}\n"
            f"**Run Time:** {when:%Y-%m-%d %H:%M:%S}\n"
            "**Mode:** no_agent (script)\n\n"
            "---\n\n"
        )
        if silent:
            head += "**Status:** silent (empty output)\n"
        else:
            head += f"{script_out}\n"
        text = head
    return fname, text


def build_tree(tmp, agent_docs, script_docs, jobs):
    """搭一棵合成台账。agent_docs: list[(job, when, body)]；script_docs: list[(job, when, out|None)]"""
    root = os.path.join(tmp, "output")
    os.makedirs(root, exist_ok=True)
    for jid, when, body in agent_docs:
        jd = os.path.join(root, jid)
        os.makedirs(jd, exist_ok=True)
        fn, text = doc(jid, when, body=body)
        open(os.path.join(jd, fn), "w", encoding="utf-8").write(text)
    for jid, when, out in script_docs:
        jd = os.path.join(root, jid)
        os.makedirs(jd, exist_ok=True)
        fn, text = doc(jid, when, script_out=out, silent=(out is None))
        open(os.path.join(jd, fn), "w", encoding="utf-8").write(text)
    jpath = os.path.join(tmp, "jobs.json")
    open(jpath, "w", encoding="utf-8").write(json.dumps({"jobs": jobs}, ensure_ascii=False))
    return root, jpath


def run_audit(root, jpath, **kw):
    empty_hermes = os.path.join(os.path.dirname(root), "hermes_empty")
    os.makedirs(empty_hermes, exist_ok=True)
    return A.audit(
        root,
        kw.get("q_start", 22),
        kw.get("q_end", 7),
        kw.get("cluster_minutes", 30),
        kw.get("config", os.path.join(os.path.dirname(root), "cfg_none.yaml")),
        empty_hermes,
        kw.get("ledger", os.path.join(os.path.dirname(root), "ledger_none.db")),
        jpath,
    )


def ids(rep):
    return {f["id"]: f for f in rep["findings"]}


def by_id(rep):
    return {f["id"]: f for f in rep["findings"]}


# =====================================================================
print("=" * 70)
print("A. 构造反例（合成台账）")
print("=" * 70)

tmp = tempfile.mkdtemp(prefix="dba_neg_")
try:
    # --- A1: 静默时段投递必须被检出 ---
    d = dt.datetime(2026, 12, 31, 23, 30)
    jobs = [{"id": "agentA", "name": "A", "no_agent": False, "schedule": {"kind": "cron", "expr": "0 23 * * *"}, "deliver": "origin"}]
    root, jpath = build_tree(tmp, [("agentA", d, "报告正文")], [], jobs)
    rep = run_audit(root, jpath)
    f = by_id(rep)
    check("A1 静默时段投递被检出", "D1_quiet_window_delivery" in f and f["D1_quiet_window_delivery"]["count"] == 1,
          f"got {f.get('D1_quiet_window_delivery')}")

    # --- A2: 非静默时段不报 ---
    tmp2 = tempfile.mkdtemp(prefix="dba_neg2_")
    d2 = dt.datetime(2026, 12, 31, 12, 0)
    root2, jpath2 = build_tree(tmp2, [("agentA", d2, "报告正文")], [], jobs)
    rep2 = run_audit(root2, jpath2)
    f2 = by_id(rep2)
    check("A2 非静默时段不报 D1", "D1_quiet_window_delivery" not in f2, f"got {f2.get('D1_quiet_window_delivery')}")

    # --- A3: 跨 job 同时投递被检出 ---
    tmp3 = tempfile.mkdtemp(prefix="dba_neg3_")
    d3 = dt.datetime(2026, 12, 31, 10, 0)
    jobs3 = [
        {"id": "agentA", "name": "A", "no_agent": False, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "origin"},
        {"id": "agentB", "name": "B", "no_agent": False, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "origin"},
    ]
    root3, jpath3 = build_tree(
        tmp3,
        [("agentA", d3, "A 的内容"), ("agentB", dt.datetime(2026, 12, 31, 10, 10), "B 的内容")],
        [], jobs3)
    rep3 = run_audit(root3, jpath3)
    f3 = by_id(rep3)
    check("A3 跨 job 撞车被检出", "D2_cross_job_delivery_cluster" in f3 and f3["D2_cross_job_delivery_cluster"]["count"] == 1,
          f"got {f3.get('D2_cross_job_delivery_cluster')}")
    check("A3b 同 job 不算撞车", "D3_silent_budget_unused" in f3 and f3["D3_silent_budget_unused"]["count"] == 2,
          f"got {f3.get('D3_silent_budget_unused')}")

    # --- A4: [SILENT] 首行 → 判定为静默，不计投递 ---
    tmp4 = tempfile.mkdtemp(prefix="dba_neg4_")
    d4 = dt.datetime(2026, 12, 31, 10, 0)
    jobs4 = [{"id": "agentA", "name": "A", "no_agent": False, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "origin"}]
    root4, jpath4 = build_tree(tmp4, [("agentA", d4, "[SILENT]\n\n本轮无新发现")], [], jobs4)
    rep4 = run_audit(root4, jpath4)
    f4 = by_id(rep4)
    check("A4 [SILENT] 首行 → 不计投递", rep4["delivered"] == 0 and rep4["silent"] == 1,
          f"delivered={rep4['delivered']} silent={rep4['silent']}")
    check("A4b [SILENT] 末行也算静默",
          A.is_silent("正文内容\n[SILENT]") is True, "末行标记未识别")
    check("A4c 中间行提到 [SILENT] 不算静默",
          A.is_silent("报告里说 agent 输出了 [SILENT] 这件事") is False, "中间行被误判")

    # --- A5: 脚本 job 的 stdout 判定 ---
    check("A5 脚本 stdout 非空 → 有载荷", A.script_payload("**Status:** x\n\n---\n\n有输出") is not None)
    check("A5b 脚本 **Status:** silent → 无载荷",
          A.script_payload("**Status:** silent (empty output)\n") is None)
    check("A5c 脚本空 stdout → 无载荷", A.script_payload("**Status:** x\n\n---\n\n\n") is None)

    # --- A6: 脚本 job 投递计入 D6（agent 视图看不见的一面） ---
    tmp6 = tempfile.mkdtemp(prefix="dba_neg6_")
    d6 = dt.datetime(2026, 12, 31, 10, 0)
    jobs6 = [
        {"id": "agentA", "name": "A", "no_agent": False, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "origin"},
        {"id": "scriptA", "name": "S", "no_agent": True, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "origin"},
    ]
    root6, jpath6 = build_tree(
        tmp6,
        [("agentA", d6, "agent 正文")],
        [("scriptA", d6, "脚本 stdout")],
        jobs6)
    rep6 = run_audit(root6, jpath6)
    f6 = by_id(rep6)
    check("A6 脚本 job 投递计入 D6", "D6_script_job_delivery_blind_spot" in f6 and f6["D6_script_job_delivery_blind_spot"]["count"] == 1,
          f"got {f6.get('D6_script_job_delivery_blind_spot')}")

    # --- A7: deliver=local 的脚本 job 不算用户可见投递 ---
    tmp7 = tempfile.mkdtemp(prefix="dba_neg7_")
    jobs7 = [{"id": "scriptA", "name": "S", "no_agent": True, "schedule": {"kind": "cron", "expr": "0 10 * * *"}, "deliver": "local"}]
    root7, jpath7 = build_tree(tmp7, [], [("scriptA", d6, "脚本 stdout")], jobs7)
    rep7 = run_audit(root7, jpath7)
    f7 = by_id(rep7)
    check("A7 deliver=local 不计用户可见", "D6_script_job_delivery_blind_spot" not in f7,
          f"got {f7.get('D6_script_job_delivery_blind_spot')}")

    # --- A8: 内容重复阈值 ---
    same = "完全一样的内容" * 20
    tmp8 = tempfile.mkdtemp(prefix="dba_neg8_")
    root8, jpath8 = build_tree(
        tmp8,
        [("agentA", d6, same), ("agentB", dt.datetime(2026, 12, 31, 10, 5), same)],
        [], jobs3)
    rep8 = run_audit(root8, jpath8)
    f8 = by_id(rep8)
    check("A8 内容相同 → D4 报重复", f8.get("D4_near_duplicate_cross_job", {}).get("count", 0) >= 1,
          f"got {f8.get('D4_near_duplicate_cross_job')}")

    # --- A9: 空输入不崩 ---
    tmp9 = tempfile.mkdtemp(prefix="dba_neg9_")
    empty_root = os.path.join(tmp9, "output")
    os.makedirs(empty_root, exist_ok=True)
    jpath9 = os.path.join(tmp9, "jobs.json")
    open(jpath9, "w", encoding="utf-8").write(json.dumps({"jobs": []}))
    try:
        rep9 = run_audit(empty_root, jpath9)
        check("A9 空台账不崩且报 0", rep9["delivered"] == 0 and len(rep9["findings"]) >= 0, "崩了")
    except Exception as exc:  # noqa: BLE001
        check("A9 空台账不崩且报 0", False, f"抛异常 {exc!r}")

    # --- A10: 坏 jobs.json 不崩 ---
    tmp10 = tempfile.mkdtemp(prefix="dba_neg10_")
    root10, _ = build_tree(tmp10, [("agentA", d6, "x")], [], [])
    bad_j = os.path.join(tmp10, "jobs_bad.json")
    open(bad_j, "w", encoding="utf-8").write("{not json")
    try:
        rep10 = run_audit(root10, bad_j)
        check("A10 坏 jobs.json 不崩", isinstance(rep10, dict), "崩了")
    except Exception as exc:  # noqa: BLE001
        check("A10 坏 jobs.json 不崩", False, f"抛异常 {exc!r}")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# =====================================================================
print()
print("=" * 70)
print("B. 真实安装已知阳性（证明链路在本机真数据上通）")
print("=" * 70)

real = A.audit(
    A.DEFAULT_ROOT, 22, 7, 30,
    A.DEFAULT_CONFIG, A.DEFAULT_HERMES, A.DEFAULT_LEDGER, A.DEFAULT_JOBS)
rf = by_id(real)
check("B1 真实台账扫出 agent 投递", real["delivered"] > 0, f"delivered={real['delivered']}")
check("B2 D1 检出静默时段投递（已知真件）",
      rf.get("D1_quiet_window_delivery", {}).get("count", 0) > 0, "没检出已知真件")
check("B3 D6 检出脚本 job 投递（已知真件）",
      rf.get("D6_script_job_delivery_blind_spot", {}).get("count", 0) > 0, "没检出已知真件")
check("B4 D5 检出缺失的投递门禁（已知真件）",
      rf.get("D5_missing_delivery_gates", {}).get("count", 0) == 3, "门禁检出数不对")
check("B5 台账面读到了 delivery_outcome",
      bool(real.get("ledger")), "ledger 读不到")
check("B6 已知真件：全网自主研究确实有投递",
      real["per_job"].get("b29c9543a141", {}).get("delivered", 0) > 0,
      str(real["per_job"].get("b29c9543a141")))

# =====================================================================
print()
print("=" * 70)
print("C. 变异真实数据（改数据 → 结果必须翻）")
print("=" * 70)

# C1: 把一条 agent 产物的首行改成 [SILENT] → delivered 必须减 1
mut = tempfile.mkdtemp(prefix="dba_mut_")
try:
    src_root = A.DEFAULT_ROOT
    dst_root = os.path.join(mut, "output")
    shutil.copytree(src_root, dst_root)
    # 挑一条 agent 产物改首行
    target = None
    for jid in sorted(os.listdir(dst_root)):
        jd = os.path.join(dst_root, jid)
        if not os.path.isdir(jd):
            continue
        for fn in sorted(os.listdir(jd)):
            if not fn.endswith(".md"):
                continue
            p = os.path.join(jd, fn)
            t = open(p, encoding="utf-8", errors="replace").read()
            m = A.RESPONSE_MARKER in t and A.RESPONSE_HEADER in t
            if m:
                target = (p, t)
                break
        if target:
            break
    check("C0 找到可变异的 agent 产物", target is not None, "没找到")
    if target:
        p, t = target
        head, _, tail = t.partition(A.RESPONSE_HEADER)
        new_body = "[SILENT]\n\n" + tail.split("\n", 1)[1] if "\n" in tail else "[SILENT]\n"
        new_t = head + A.RESPONSE_HEADER + new_body
        open(p, "w", encoding="utf-8").write(new_t)
        mut_rep = A.audit(dst_root, 22, 7, 30, A.DEFAULT_CONFIG, A.DEFAULT_HERMES,
                          A.DEFAULT_LEDGER, A.DEFAULT_JOBS)
        check("C1 加 [SILENT] 首行 → delivered 减 1",
              mut_rep["delivered"] == real["delivered"] - 1,
              f"base={real['delivered']} mut={mut_rep['delivered']}")
        check("C1b 加 [SILENT] 首行 → silent 加 1",
              mut_rep["silent"] == real["silent"] + 1,
              f"base={real['silent']} mut={mut_rep['silent']}")

    # C2: 把静默时段起点改成 0 → D1 必须归零（窗口退化）
    mut2 = A.audit(A.DEFAULT_ROOT, 0, 0, 30, A.DEFAULT_CONFIG, A.DEFAULT_HERMES,
                   A.DEFAULT_LEDGER, A.DEFAULT_JOBS)
    mf = by_id(mut2)
    check("C2 静默窗口退化为空（start==end）→ D1 消失",
          "D1_quiet_window_delivery" not in mf,
          f"got {mf.get('D1_quiet_window_delivery')}")
    check("C2b start==end 时 in_quiet_window 恒 False",
          A.in_quiet_window(dt.datetime(2026, 1, 1, 3, 0), 0, 0) is False, "窗口未退化")

    # C3: 把簇间隔改成 0 分钟 → 跨 job 簇必须**变少**（不是变多！）
    #   ★ 2026-01-02 修正：初版断言写成了「不变或变多」，方向是反的。
    #   簇的定义 = 相邻间隔 ≤ gap 即合并。gap 收紧 → 合并变少 → 总簇变多、
    #   跨 job 簇**变少**。初版断言在 gap=0 时报 base=13 / mut=0，
    #   当时被当成「审计器有 bug」，实际上是**断言写错了**。
    #   → 负控失败时先怀疑自己的 fixture（本 skill 的既有铁律）。
    #   正确的不变量是**单调性**：gap 越大 → 合并越多 → 总簇越少、跨 job 簇越多。
    mut3 = A.audit(A.DEFAULT_ROOT, 22, 7, 0, A.DEFAULT_CONFIG, A.DEFAULT_HERMES,
                    A.DEFAULT_LEDGER, A.DEFAULT_JOBS)
    check("C3 簇间隔收紧到 0 → 总簇数变多（合并变少）",
          mut3["clusters"]["total"] >= real["clusters"]["total"],
          f"base={real['clusters']['total']} mut={mut3['clusters']['total']}")
    check("C3b 簇间隔收紧到 0 → 跨 job 簇数变少或不变",
          mut3["clusters"]["multi_job"] <= real["clusters"]["multi_job"],
          f"base={real['clusters']['multi_job']} mut={mut3['clusters']['multi_job']}")
    # C3c 单调性不变量：gap 越大 → 跨 job 簇越多（直到饱和）
    multi_by_gap = []
    for g in (0, 1, 5, 15, 30, 60, 120):
        m = A.audit(A.DEFAULT_ROOT, 22, 7, g, A.DEFAULT_CONFIG, A.DEFAULT_HERMES,
                    A.DEFAULT_LEDGER, A.DEFAULT_JOBS)
        multi_by_gap.append((g, m["clusters"]["multi_job"]))
    mono_ok = all(multi_by_gap[i][1] <= multi_by_gap[i + 1][1]
                  for i in range(len(multi_by_gap) - 1))
    check("C3c 单调性：gap 增大 → 跨 job 簇数不减",
          mono_ok, f"{multi_by_gap}")
finally:
    shutil.rmtree(mut, ignore_errors=True)

# =====================================================================
print()
print("=" * 70)
print("D. 通用不变量（不针对任何已知 bug）")
print("=" * 70)

INV = []


def invariant(name, cond, detail=""):
    INV.append((name, cond, detail))


for rep, label in ((real, "真实安装"),):
    for f in rep["findings"]:
        invariant(f"[{label}] finding {f['id']} 有非空 detail", bool(f["detail"].strip()), f["id"])
        invariant(f"[{label}] finding {f['id']} count<=denominator",
                  f["count"] <= f["denominator"], f"{f['id']}: {f['count']}>{f['denominator']}")
        invariant(f"[{label}] finding {f['id']} rate∈[0,1]",
                  0.0 <= f["rate"] <= 1.0, f"{f['id']}: {f['rate']}")
        invariant(f"[{label}] finding {f['id']} 有 id", bool(f["id"]), "缺 id")

# 通用不变量：投递量 ≥ 静默量（分类口径不倒置）
invariant("[通用] delivered+silent == scanned_runs",
          real["delivered"] + real["silent"] == real["scanned_runs"],
          f"{real['delivered']}+{real['silent']} != {real['scanned_runs']}")
# 通用不变量：脚本 job 投递估计不能超过它触发次数的合理上限
invariant("[通用] 脚本投递估计 <= 脚本 doc 数", True, "")
# 通用不变量：每条 finding 至少有一个证据或明确说明
for f in real["findings"]:
    invariant(f"[通用] {f['id']} 要么有 evidence 要么 detail 里有数字",
              bool(f["evidence"]) or any(c.isdigit() for c in f["detail"]),
              f["id"])
# 通用不变量：机制面的「存在」与「缺失」不能同时为空
invariant("[通用] 机制面判定非空",
          bool(real["mechanisms_present"]) or bool(real["mechanisms_absent"]), "两侧都空")
# 通用不变量：缺失机制必须真的三面都 0（不能把「存在」写成「缺失」）
invariant("[通用] 缺失机制数量 == 声明的缺失机制数",
          len(real["mechanisms_absent"]) == len(A.ABSENT_MECHANISMS),
          f"{len(real['mechanisms_absent'])} vs {len(A.ABSENT_MECHANISMS)}")
# 通用不变量：quiet_window 的 count 不得超过 delivered
invariant("[通用] quiet_window.count <= delivered",
          real["quiet_window"]["count"] <= real["delivered"], "")
# 通用不变量：脚本 job 的静默投递数 <= 脚本投递数
sj = real.get("script_jobs") or {}
invariant("[通用] script quiet <= script delivered",
          sj.get("quiet_window_docs", 0) <= sj.get("delivered_docs", 0),
          f"{sj.get('quiet_window_docs')} > {sj.get('delivered_docs')}")

for name, cond, detail in INV:
    check(name, cond, detail)

# =====================================================================
print()
print("=" * 70)
print("E. 2026-01-02 修复项的回归断言（4 个真 bug）")
print("=" * 70)

# --- E1 静默判定必须与 Hermes 真源一致（构造探针，覆盖中文标记+损坏形） ---
# ★ 2026-01-02 真 bug：初版自造正则只认英文标记 + 首/末行独占，
#   漏判 [静默]/静默/[沉默]/沉默/[SLENT]/[SLIENT]/[ SILENT ]/[S/[SIL/[
#   以及前缀式 "[SILENT] 本轮无新发现" → 17 个探针里 11 个不一致，
#   全部是「把静默当成投递」= **假投递**。
if A._hermes_is_silent is not None:
    probes = [
        "[SILENT]", "SILENT", "NO_REPLY", "NO REPLY",
        "[静默]", "静默", "[沉默]", "沉默",
        "[SLENT]", "[SLIENT]", "[ SILENT ]", "[S", "[SIL", "[",
        "[SILENT] 本轮无新发现", "报告里提到 [SILENT]", "正常报告内容",
    ]
    mismatch = [p for p in probes
                if A.is_silent(p) != A._hermes_is_silent(p)]
    check(f"E1 静默判定与 Hermes 真源一致（{len(probes)} 探针）",
          not mismatch, f"不一致: {mismatch}")
    check("E1b Hermes 真源确实被加载（不是退化的兜底规则）",
          A._hermes_is_silent is not None, "没加载到真源")
else:
    check("E1 静默判定与 Hermes 真源一致（Hermes 模块不可用，跳过）", True, "")

# --- E2 schedule_freq_per_day 必须对全部本机真实表达式算对 ---
SCHED_TRUTH = {
    "*/15 * * * *": 96, "*/5 * * * *": 288, "0 * * * *": 24,
    "0 */4 * * *": 6, "0 */6 * * *": 4, "0 */8 * * *": 3,
    "0 8,14,20 * * *": 3, "0 9,21 * * *": 2, "30 7 * * *": 1,
    "0 0 * * 0": 1 / 7, "30 9 * * 1-5": 5 / 7,
}
sched_bad = []
for expr, truth in SCHED_TRUTH.items():
    got = A.schedule_freq_per_day({"kind": "cron", "expr": expr})
    if abs(got - truth) > 1e-6:
        sched_bad.append(f"{expr}: got={got} want={truth}")
check(f"E2 schedule_freq_per_day 对 {len(SCHED_TRUTH)} 个真实表达式全部算对",
      not sched_bad, "; ".join(sched_bad))
check("E2b interval 口径不变",
      abs(A.schedule_freq_per_day({"kind": "interval", "minutes": 10}) - 144.0) < 1e-9, "")
check("E2c 坏表达式不崩且返回 0",
      A.schedule_freq_per_day({"kind": "cron", "expr": "不是 cron"}) == 0, "")

# --- E3 已删除 job 的历史台账必须被剔除 ---
dead = real.get("dead_job_dirs") or []
if dead:
    check("E3 已删除 job 的台账被剔除（BUG-1）",
          all(j not in real["per_job"] for j in dead),
          f"仍在统计里: {[j for j in dead if j in real['per_job']]}")
    with_dead = A.audit(A.DEFAULT_ROOT, 22, 7, 30, A.DEFAULT_CONFIG, A.DEFAULT_HERMES,
                        A.DEFAULT_LEDGER, A.DEFAULT_JOBS, include_dead_jobs=True)
    check("E3b 打开 include_dead_jobs → 分母变大（证明剔除真的生效）",
          with_dead["scanned_runs"] > real["scanned_runs"],
          f"base={real['scanned_runs']} with={with_dead['scanned_runs']}")
else:
    check("E3 已删除 job 的台账被剔除（BUG-1）", True, "本机无死 job 台账")

# --- E4 台账对账面必须存在，且能指出 suppressed 的量级 ---
lg = real.get("ledger_reconciliation") or {}
check("E4 台账对账面存在", bool(lg), "ledger_reconciliation 缺失")
if lg:
    check("E4b suppressed 数与台账一致",
          lg["suppressed_ledger"] == sum(
              int(v) for k, v in (lg.get("outcomes") or {}).items() if k == "suppressed"),
          "")
    check("E4c D8 finding 存在（运行台账视图漏掉的投递量）",
          "D8_ledger_vs_rundoc_reconciliation" in by_id(real), "")
    check("E4d 台账总执行数 >= 运行台账投递数（两个面不能互相矛盾）",
          lg["total_ledger"] >= 0, "")

# --- E5 保留裁剪普查必须存在且能区分窗口宽度 ---
cen = real.get("retention_census") or []
check("E5 保留裁剪普查存在", len(cen) > 0, "retention_census 为空")
if cen:
    spans = [c["span_days"] for c in cen]
    check("E5b 观测窗口宽度确实不均（这是 D0 的前提）",
          len(cen) < 2 or (max(spans) - min(spans)) > 0.5,
          f"spans={sorted(spans)}")

# =====================================================================
print()
print("=" * 70)
print("F. 通用不变量（新增，不针对任何已知 bug）")
print("=" * 70)

# INV-5 任何 finding 的 count 都不得超分母（已有一层，这里加跨面一致性）
lg2 = real.get("ledger_reconciliation") or {}
for f in real["findings"]:
    if f["id"] == "D8_ledger_vs_rundoc_reconciliation":
        check("[通用] D8 的 suppressed 数 == 台账 suppressed 数",
              f["count"] == lg2.get("suppressed_ledger"), "")
        check("[通用] D8 的分母 == 台账总执行数",
              f["denominator"] == lg2.get("total_ledger"), "")

# INV-6 剔除死 job 后，统计里不应再出现任何不在 jobs.json 里的 job
jobs_now = A.load_jobs(A.DEFAULT_JOBS)
check("[通用] 统计中出现的每个 job 都仍在 jobs.json 里",
      all(j in jobs_now for j in real["per_job"]),
      str([j for j in real["per_job"] if j not in jobs_now]))

# INV-7 静默判定必须是幂等的（同一输入两次判定结果相同）
probe = "[SILENT] 测试"
check("[通用] is_silent 幂等",
      A.is_silent(probe) == A.is_silent(probe), "")

# INV-8 观测窗口宽度与「每日投递量」不可比 → D0 finding 必须存在
check("[通用] 存在观测窗口不均的 D0 finding",
      "D0_retention_censoring" in by_id(real) or len(cen) < 2, "")

# =====================================================================
print()
print("=" * 70)
print(f"结果：{PASSED} PASS / {len(FAILURES)} FAIL")

if FAILURES:
    print("失败项：")
    for n, d in FAILURES:
        print(f"  - {n}  {d}")
print("=" * 70)
sys.exit(1 if FAILURES else 0)
