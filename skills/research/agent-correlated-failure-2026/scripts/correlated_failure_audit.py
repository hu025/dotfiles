#!/usr/bin/env python3
"""
correlated_failure_audit.py — Agent 群体「相关失效 / 单一种植」审计器

为什么需要这个脚本
------------------
多 agent 系统（Hermes cron 舰队、子 agent 群体、投票/辩论管线）的可靠性计算
普遍假设「不同 agent 的错误相互独立」。2026 年的多篇文献证明这个假设是错的：

  * ACM AI Letters 2026, "When Too Many Cooks Spoil the Broth" (doi 10.1145/3847307)
    —— 4 个独立 GPT-4o 实例在冷门事实上 56% 给出一致错误答案，
       独立性预期仅 0.39%（≈140× 违反）；**跨模型家族复现同样无效**
       (GPT/Claude/Llama 三家族一致率 55%，与同家族 56% 无显著差异, p=0.41)。
       结论：**换供应商不能消除相关失效**，真正驱动因素是「查询本身罕见」。
  * arXiv:2611.07140 "More Agents, More Reliable?"
    —— beta-factor 分解：θ_sys = θ_V + (1-θ_V)·Φ，
       其中共同原因占比 γ（common-cause fraction）。
       γ=1 时再加冗余 agent 也不会比最强单个 agent 更可靠。
  * Gradient Institute 2025《Risk Analysis Techniques for Governed LLM-based MAS》
    —— **Monoculture Collapse**（单一种植崩塌）：所有 agent 同一 base model
       → 相关脆弱性；冗余反而可能同刻全灭，「共识外观」掩盖了集体错误。

本脚本在本机实测：
  1. 枚举 cron 舰队每个 job 的**模型来源**（provider / model / api_key_env / base_url）
     → 计算「单一种植度」：多少比例的 agent 路径共用同一把 key 或同一端点。
  2. 解析每次运行的**产物文件**首行 `(FAILED)` 标记 → 得到 (job, run) 失败标签。
  3. 计算**实测相关度 ρ**：观测到的「多 job 同刻共败」频率 vs 独立性预期。
  4. 输出**可执行的加固建议**（哪些 job 需错峰 / 哪些需要真正的异源供应商）。

只读：不写任何文件，不改 cron 配置。
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import sqlite3
import sys

CRON = os.path.expanduser("~/.hermes/cron")
CONFIG = os.path.expanduser("~/.hermes/config.yaml")

# 失败种类标记。**顺序很重要**：必须让「根因」优先于「包装」。
# 教训（2026-12-25 实测踩到）：先用 `Traceback` 匹配会命中包装行，
# 明明真实根因是配额耗尽（2067）却报成 Traceback —— 配额占比被算成 0%。
# 所以：先匹配带编号的配额/授权码，再匹配异常类型名。
QUOTA_PAT = re.compile(
    r"(HTTP\s*(429|402|401|500|503)\b"
    r"|\b2067\b|\b2056\b"
    r"|insufficient_balance"
    r"|Token Plan|quota|rate.?limit)",
    re.I,
)
WRAP_PAT = re.compile(
    r"(Gateway draining|service_draining|GatewayUnavailable"
    r"|Traceback \(most recent call last\)"
    r"|RuntimeError|KeyError|TimeoutError"
    r"|No module named"
    r"|timed out)",
    re.I,
)


def classify_error(txt):
    """返回该次运行失败的根因类别；根因优先于包装异常。"""
    m = QUOTA_PAT.search(txt)
    if m:
        return "quota/" + m.group(0)[:40]
    m = WRAP_PAT.search(txt)
    if m:
        return m.group(0)[:48]
    return "unknown"


# --------------------------------------------------------------------------
# 1. fleet 枚举
# --------------------------------------------------------------------------
def load_jobs():
    p = os.path.join(CRON, "jobs.json")
    data = json.loads(open(p, encoding="utf-8").read(), strict=False)
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    out = []
    for j in jobs:
        if not isinstance(j, dict):
            continue
        no_agent = bool(j.get("no_agent")) or bool(j.get("script"))
        out.append({
            "id": j.get("id", "?"),
            "name": j.get("name", "?"),
            "no_agent": no_agent,
            "schedule": (j.get("schedule") or {}).get("expr", ""),
            "model": j.get("model_snapshot") or j.get("model"),
            "provider": j.get("provider_snapshot") or j.get("provider"),
            "enabled": j.get("enabled", True),
            "state": j.get("state"),
            "paused_reason": j.get("paused_reason"),
            "last_failure": (j.get("last_failure") or {}).get("detail"),
        })
    return out


def parse_config_providers():
    """从 config.yaml 抽 (model, provider, base_url, api_key_env) 组合。"""
    txt = open(CONFIG, encoding="utf-8", errors="ignore").read()
    provs = []
    # fallback_providers 段
    fb = []
    m = re.search(r"^fallback_providers:\s*$", txt, re.M)
    if m:
        seg = txt[m.end():]
        nxt = re.search(r"^[a-z_]+:\s*$", seg, re.M)
        seg = seg[: nxt.start()] if nxt else seg
        for blk in re.split(r"\n\s*-\s+", seg):
            if "model:" not in blk:
                continue
            fb.append({
                "model": (re.search(r"model:\s*(\S+)", blk) or [None, None])[1],
                "provider": (re.search(r"provider:\s*(\S+)", blk) or [None, None])[1],
                "base_url": (re.search(r"base_url:\s*'?([^'\n]*)'?", blk) or [None, None])[1],
                "api_key_env": (re.search(r"api_key_env:\s*(\S+)", blk) or [None, None])[1],
            })
    # 主模型
    main = {}
    mm = re.search(r"^model:\s*\n\s+provider:\s*(\S+)\s*\n\s+default:\s*(\S+)", txt, re.M)
    if mm:
        main = {"model": mm.group(2), "provider": mm.group(1)}
    return main, fb


# --------------------------------------------------------------------------
# 2. 运行产物 → (job, run) 失败标签
# --------------------------------------------------------------------------
def scan_run_evidence():
    """
    扫 ~/.hermes/cron/output/<job_id>/<ts>.md，解析每次运行的成败。

    只看首行 `(FAILED)` 判定成败；错误种类用 classify_error 提取**根因**
    （配额码优先于 Traceback 包装行）。
    """
    root = os.path.join(CRON, "output")
    runs = {}
    if not os.path.isdir(root):
        return runs
    for jid in sorted(os.listdir(root)):
        d = os.path.join(root, jid)
        if not os.path.isdir(d):
            continue
        lst = []
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".md"):
                continue
            fp = os.path.join(d, fn)
            try:
                txt = open(fp, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            head = txt.splitlines()[0] if txt else ""
            ts = fn[:-3]
            failed = "(FAILED)" in head
            kind = classify_error(txt) if failed else None
            lst.append((ts, failed, kind))
        if lst:
            runs[jid] = lst
    return runs


# --------------------------------------------------------------------------
# 3. 相关度计算
# --------------------------------------------------------------------------
def days_overlap(runs):
    """返回 day -> {job_id: failed?}，仅统计 agent 型 job。"""
    per_day = collections.defaultdict(dict)
    for jid, lst in runs.items():
        for ts, failed, _k in lst:
            day = ts[:10]
            per_day[day][jid] = failed
    return per_day


def correlation_metrics(runs, agent_ids):
    """
    相关度用**联合失效**度量，而不是「≥2 失败」。

    为什么不用「≥2」：那个统计量会被大量「全都没失败」的日子稀释，
    真实的单一种植信号（配额池耗尽 → 所有 agent job 同刻死）被摊平。
    ACM AI Letters 的做法也是看**一致性**：n 个 agent 同时答对/答错的比例。

    两个指标：
      A) 联合失效率 P(当天所有运行的 agent job 全失败 | 当天≥1 个失败)
         —— 单一种植的直接指纹。独立假设下 ≈ p^(n-1)。
      B) 联合失效 P(当天 n 个 agent job 全失败) vs p^n
         —— 文献里的 p^n 假设被打破的幅度。
    """
    per_day = days_overlap(runs)
    days = sorted(per_day)

    marg = {}
    for jid in agent_ids:
        lst = runs.get(jid, [])
        marg[jid] = (sum(1 for _ts, f, _k in lst if f), len(lst))

    total_runs = sum(t for _f, t in marg.values())
    total_fails = sum(f for f, t in marg.values())
    p = (total_fails / total_runs) if total_runs else 0.0

    days_with_any = 0          # 当天至少 1 个 agent job 运行过
    joint_all_fail_days = 0    # 当天所有 agent job 都失败
    any_fail_days = 0          # 当天至少 1 个 agent job 失败
    joint_all_fail_among_any = 0   # 且全失败
    per_day_detail = []
    exp_joint = 0.0             # 独立性预期 P(全失败)

    for d in days:
        jj = per_day[d]
        ran = [j for j in agent_ids if jj.get(j) is not None]
        failed = [j for j in ran if jj.get(j) is True]
        n = len(ran)
        if n:
            days_with_any += 1
        if failed:
            any_fail_days += 1
        if ran and len(failed) == n and n >= 2:
            joint_all_fail_days += 1
        if failed and ran and len(failed) == n:
            joint_all_fail_among_any += 1
        if n >= 2:
            exp_joint += (p ** n)
        per_day_detail.append((d, len(failed), failed, n))

    obs_joint_ratio = (joint_all_fail_days / days_with_any) if days_with_any else 0.0
    exp_joint_ratio = (exp_joint / days_with_any) if days_with_any else 0.0
    rho_joint = (obs_joint_ratio / exp_joint_ratio) if exp_joint_ratio > 0 else None

    # 条件指纹：一旦某个 job 撞了配额墙，当天其他 job 是否跟着一起死
    cond_obs = (joint_all_fail_among_any / any_fail_days) if any_fail_days else 0.0
    cond_exp = None
    if any_fail_days and p:
        # 独立假设: P(其余 n-1 也失败 | 已知某个失败) ≈ p^(n-1)，n 取典型并发数
        n_typ = max(2, round(sum(len(runs.get(j, [])) for j in agent_ids) /
                             max(1, days_with_any)))
        cond_exp = p ** (n_typ - 1)
    rho_cond = (cond_obs / cond_exp) if cond_exp else None

    return {
        "marginal": marg,
        "p": p,
        "days": len(days),
        "days_with_any": days_with_any,
        "any_fail_days": any_fail_days,
        "joint_all_fail_days": joint_all_fail_days,
        "observed_joint_ratio": obs_joint_ratio,
        "expected_joint_ratio_independence": exp_joint_ratio,
        "rho_joint_multiplier": rho_joint,
        "cond_observed_all_fail_given_any": cond_obs,
        "cond_expected_independence": cond_exp,
        "rho_conditional_multiplier": rho_cond,
        "per_day": per_day_detail,
    }


# --------------------------------------------------------------------------
# 4. 单一种植度
# --------------------------------------------------------------------------
def monoculture_metrics(agent_jobs, main, fallbacks):
    """按「共享的 key / 端点」给 agent 路径分组。"""
    groups = collections.defaultdict(list)
    for j in agent_jobs:
        groups["primary:" + str(main.get("model") or "?")].append(j["name"])
    for fb in fallbacks:
        groups[f"fallback:{fb.get('provider')}/{fb.get('model')}"].append(
            fb.get("base_url") or fb.get("api_key_env") or "?")

    key_envs = {fb.get("api_key_env") for fb in fallbacks if fb.get("api_key_env")}
    endpoints = {fb.get("base_url") for fb in fallbacks if fb.get("base_url")}

    # 真正的单一种植判定：全部可用路径是否共用同一把 key
    all_keys = key_envs | ({os.environ.get("MINIMAX_API_KEY") and "MINIMAX_API_KEY"} if os.environ.get("MINIMAX_API_KEY") else set())
    one_key = len(all_keys) <= 1
    one_endpoint = len(endpoints) <= 1

    return {
        "groups": {k: v for k, v in groups.items()},
        "distinct_key_envs": sorted(all_keys),
        "distinct_endpoints": sorted(endpoints),
        "single_key": one_key,
        "single_endpoint": one_endpoint,
        "fallback_count": len(fallbacks),
    }


def cascade_metrics(runs, agent_ids):
    """
    级联检验（区分「共享池级联」与「各自随机失败」）：

    若 agent job 共用一个配额池，那么当天**第一个** job 撞墙（池被耗尽）后，
    后续 job 在额度恢复前也会失败 → 「首跑失败」这一天的后续失败率
    应显著高于「首跑成功」那天的后续失败率。

    倍数 = 1 → 无级联特征（失败互相独立，异源冗余有效）
    倍数 > 1 → 有级联特征（共享池是共同原因，异源冗余才有效）
    """
    per_day = collections.defaultdict(list)
    for jid in agent_ids:
        for ts, failed, _k in runs.get(jid, []):
            per_day[ts[:10]].append((ts[11:16], failed))

    first_fail_days = 0
    first_ok_days = 0
    lf = lt = 0        # 首跑失败 → 后续
    of = ot = 0        # 首跑成功 → 后续
    full_collapse = 0

    for d, lst in per_day.items():
        lst.sort()
        if not lst:
            continue
        rest = lst[1:]
        if lst[0][1]:
            first_fail_days += 1
            lt += len(rest)
            lf += sum(1 for x in rest if x[1])
            if rest and all(x[1] for x in rest):
                full_collapse += 1
        else:
            first_ok_days += 1
            ot += len(rest)
            of += sum(1 for x in rest if x[1])

    r_after_fail = (lf / lt) if lt else None
    r_after_ok = (of / ot) if ot else None
    mult = None
    if r_after_fail is not None and r_after_ok:
        mult = r_after_fail / r_after_ok if r_after_ok else None

    return {
        "days_with_agent_runs": first_fail_days + first_ok_days,
        "first_run_failed_days": first_fail_days,
        "first_run_ok_days": first_ok_days,
        "later_fail_after_first_fail": lf,
        "later_total_after_first_fail": lt,
        "later_fail_after_first_ok": of,
        "later_total_after_first_ok": ot,
        "rate_after_first_fail": r_after_fail,
        "rate_after_first_ok": r_after_ok,
        "cascade_multiplier": mult,
        "full_collapse_days": full_collapse,
    }


def self_test():
    """
    自检：造两个**反例**数据源，验证相关度计算确实能区分单一种植与独立失效。

    只跑真实安装永远发现不了自己的 bug —— 必须构造反例。
      T1 单一种植（monoculture）：所有 agent job 共享同一配额池，
         撞墙那天**全部**一起失败。
      T2 独立失效（independent）：每个 agent job 各自随机失败，
         联合失败概率 ≈ p^n，应该极小。
    断言：T1 的联合失效率 >> T2 的联合失效率，且 T1 的 ρ_ratio >= 2。
    """
    import random

    def synth(monoculture: bool, days=200, n_jobs=4, p=0.35, seed=7):
        """
        造合成数据。注意 **ts 必须每天唯一**，否则日期会塌陷成同一天，
        级联检验就分不出「首跑」和「后续」——2026-12-25 自检第一次就踩了这个坑。
        每个 job 给一个不同小时，保证同一天的多次运行有稳定先后顺序。
        """
        rng = random.Random(seed)
        runs = {}
        for j in range(n_jobs):
            lst = []
            for day in range(days):
                mm = (day // 28) + 1
                dd = (day % 28) + 1
                ts = f"2026-{mm:02d}-{dd:02d}_{j:02d}"
                if monoculture:
                    # 共享配额池每 10 天耗尽一次 → 那天所有 job 全灭
                    failed = (day % 10 == 3) or (rng.random() < 0.05)
                else:
                    failed = rng.random() < p
                lst.append((ts, failed, None))
            runs[f"job{j}"] = lst
        return runs

    ids = {f"job{i}" for i in range(4)}
    m_mono = correlation_metrics(synth(True), ids)
    m_ind = correlation_metrics(synth(False), ids)

    ok = True
    print("=== SELF-TEST ===")
    print(f"T1 单一种植: 联合失效率={m_mono['observed_joint_ratio']:.4f} "
          f"ρ_ratio={m_mono['rho_joint_multiplier']}")
    print(f"T2 独立失效: 联合失效率={m_ind['observed_joint_ratio']:.4f} "
          f"ρ_ratio={m_ind['rho_joint_multiplier']}")
    if not (m_mono["observed_joint_ratio"] > m_ind["observed_joint_ratio"] * 3):
        print("  ✗ FAIL: 单一种植的联合失效率没有显著高于独立")
        ok = False
    else:
        print("  ✓ 单一种植联合失效率 >> 独立")
    if not (m_mono["rho_joint_multiplier"] and m_mono["rho_joint_multiplier"] >= 2):
        print("  ✗ FAIL: 单一种植的 ρ_ratio 应当 >= 2")
        ok = False
    else:
        print("  ✓ 单一种植 ρ_ratio >= 2")
    if not (m_ind["rho_joint_multiplier"] is not None and m_ind["rho_joint_multiplier"] < 2):
        print("  ✗ FAIL: 独立情形不应报出高相关")
        ok = False
    else:
        print("  ✓ 独立情形未误报高相关")

    # 空输入
    m_empty = correlation_metrics({}, set())
    if m_empty["p"] != 0.0 or m_empty["observed_joint_ratio"] != 0.0:
        print("  ✗ FAIL: 空输入未安全返回 0")
        ok = False
    else:
        print("  ✓ 空输入安全返回 0（无除零）")

    # 级联检验：合成单一种植应给出 >1 的级联倍数
    c_mono = cascade_metrics(synth(True), ids)
    c_ind = cascade_metrics(synth(False), ids)
    print(f"T1 单一种植: 级联倍数={c_mono['cascade_multiplier']}")
    print(f"T2 独立失效: 级联倍数={c_ind['cascade_multiplier']}")
    if not (c_mono["cascade_multiplier"] and c_mono["cascade_multiplier"] > 1.2):
        print("  ✗ FAIL: 单一种植合成数据应报出级联倍数 > 1.2")
        ok = False
    else:
        print("  ✓ 单一种植报出级联特征")
    if not (c_ind["cascade_multiplier"] and c_ind["cascade_multiplier"] < 1.2):
        print("  ✗ FAIL: 独立数据不应报出级联")
        ok = False
    else:
        print("  ✓ 独立数据未误报级联")

    print("SELF-TEST:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Agent 群体相关失效 / 单一种植审计")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--top-days", type=int, default=8, help="列出共败最多的日期")
    ap.add_argument("--self-test", action="store_true", help="跑合成反例自检")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    jobs = load_jobs()
    agent_jobs = [j for j in jobs if not j["no_agent"]]
    script_jobs = [j for j in jobs if j["no_agent"]]

    main_model, fallbacks = parse_config_providers()
    runs = scan_run_evidence()
    agent_ids = {j["id"] for j in agent_jobs}
    # 只保留确实有运行产物的 agent job
    agent_with_runs = {jid for jid in agent_ids if jid in runs}

    m = correlation_metrics(runs, agent_with_runs)
    casc = cascade_metrics(runs, agent_with_runs)
    mono = monoculture_metrics(agent_jobs, main_model, fallbacks)

    if args.json:
        print(json.dumps({
            "fleet": {"total_jobs": len(jobs), "agent_jobs": len(agent_jobs),
                      "script_jobs": len(script_jobs)},
            "monoculture": mono,
            "correlation": {k: v for k, v in m.items() if k != "per_day"},
            "cascade": casc,
            "marginal": {jid: {"fails": f, "runs": t, "rate": (f / t if t else None)}
                         for jid, (f, t) in m["marginal"].items()},
        }, ensure_ascii=False, indent=2))
        return 0

    W = 78
    print("=" * W)
    print("Agent 群体相关失效 / 单一种植审计")
    print("=" * W)
    print(f"舰队: {len(jobs)} job  (agent 型 {len(agent_jobs)} / 脚本型 {len(script_jobs)})")
    print()

    print("【一】单一种植度 (monoculture)")
    print(f"  主模型        : {main_model.get('provider')}/{main_model.get('model')}")
    print(f"  fallback 数   : {mono['fallback_count']}")
    for k, v in mono["groups"].items():
        print(f"    - {k}: {v}")
    print(f"  实际使用的 key 环境变量 : {mono['distinct_key_envs']}")
    print(f"  实际使用的端点          : {mono['distinct_endpoints']}")
    print(f"  ⇒ 共用同一把 key : {'是 ⚠ 单一种植' if mono['single_key'] else '否'}")
    print(f"  ⇒ 共用同一端点   : {'是 ⚠ 单一种植' if mono['single_endpoint'] else '否'}")
    print("  依据: '换供应商不能消除相关失效'（ACM AI Letters 2026, 跨家族复现 p=0.41）")
    print()

    print("【二】边际失败率（每个 agent job）")
    for jid, (f, t) in sorted(m["marginal"].items(), key=lambda kv: -kv[1][0]):
        nm = next((j["name"] for j in agent_jobs if j["id"] == jid), jid)
        rate = f"{f/t:.3f}" if t else "n/a"
        print(f"  {nm:28s} {f:3d}/{t:<4d} = {rate}")
    print(f"  合计边际失败率 p = {m['p']:.4f}")
    print()

    print("【三】相关度 ρ（联合失效 vs 独立性预期）")
    print(f"  有 agent 运行记录的日期数      : {m['days_with_any']}")
    print(f"  其中至少 1 个失败的日期数      : {m['any_fail_days']}")
    print(f"  ★ 当天所有 agent job 全失败的日 : {m['joint_all_fail_days']}")
    print(f"  观测联合失效率                : {m['observed_joint_ratio']:.4f}")
    print(f"  独立性预期 (p^n 加权)          : {m['expected_joint_ratio_independence']:.4f}")
    if m["rho_joint_multiplier"] is not None:
        mult = m["rho_joint_multiplier"]
        verdict = ("强正相关（单一种植指纹）" if mult >= 2 else
                   "弱相关（接近独立）" if mult >= 1 else "负相关（低于独立）")
        print(f"  ⇒ 联合失效 ρ_ratio             : {mult:.2f}×  → {verdict}")
    else:
        print("  ⇒ 联合失效 ρ_ratio: 无法估计（独立性预期为 0）")
    print()
    print("  条件指纹（已知某个 job 失败 → 其余是否跟着一起死）:")
    print(f"    观测 P(全失败 | 至少一个失败) : {m['cond_observed_all_fail_given_any']:.4f}")
    if m["cond_expected_independence"] is not None:
        print(f"    独立性预期                    : {m['cond_expected_independence']:.4f}")
        if m["rho_conditional_multiplier"] is not None:
            print(f"    ⇒ 条件相关倍数                : {m['rho_conditional_multiplier']:.2f}×")
    print()

    print("【四】共败最集中的日期")
    detail = sorted(m["per_day"], key=lambda x: -x[1])[: args.top_days]
    name_by_id = {j["id"]: j["name"] for j in agent_jobs}
    for d, n, jids, nran in detail:
        if n == 0:
            continue
        names = ", ".join(name_by_id.get(j, j) for j in jids)
        tag = " ★全灭" if n == nran and nran >= 2 else ""
        print(f"  {d}: {n}/{nran} 个 agent job 失败{tag} → {names}")
    print()

    print("【四-C】级联检验（共享池级联 vs 各自随机失败）")
    print(f"  有 agent 运行的天数           : {casc['days_with_agent_runs']}")
    print(f"    其中当天首跑就失败的天数    : {casc['first_run_failed_days']}")
    print(f"    当天首跑成功的天数          : {casc['first_run_ok_days']}")
    if casc["rate_after_first_fail"] is not None:
        print(f"  后续失败率 | 首跑失败        : {casc['later_fail_after_first_fail']}/"
              f"{casc['later_total_after_first_fail']} = {casc['rate_after_first_fail']:.1%}")
    if casc["rate_after_first_ok"] is not None:
        print(f"  后续失败率 | 首跑成功        : {casc['later_fail_after_first_ok']}/"
              f"{casc['later_total_after_first_ok']} = {casc['rate_after_first_ok']:.1%}")
    if casc["cascade_multiplier"] is not None:
        mult = casc["cascade_multiplier"]
        print(f"  ⇒ 级联倍数                    : {mult:.2f}×")
        if mult > 1.2:
            print("  ⇒ 有级联特征：撞墙后后续 agent 也一起死 → 共同原因 = 共享配额池")
            print("     ⇒ 同一供应商的 fallback **不是**冗余，只是换条队列")
        else:
            print("  ⇒ 无明显级联特征")
    print(f"  ★ 整日全灭的天数             : {casc['full_collapse_days']}")
    print()

    print("【四-B】失败根因分布（根因优先于包装异常）")
    kinds = collections.Counter()
    for jid in agent_with_runs:
        for _ts, f, k in runs.get(jid, []):
            if f:
                kinds[k or "unknown"] += 1
    quota_n = sum(v for k, v in kinds.items() if k.startswith("quota/"))
    tot_n = sum(kinds.values())
    for k, v in kinds.most_common():
        print(f"  {v:3d}  {k}")
    if tot_n:
        print(f"  ⇒ 配额类(共享配额池)占比: {quota_n}/{tot_n} = {quota_n/tot_n:.1%}")
        if quota_n / tot_n >= 0.5:
            print("  ⇒ 主导根因 = **共享配额池耗尽**，即单一种植的直接证据")
    print()

    print("【五】建议")
    print("  1) 共用一把 key ⇒ fallback 只是「同供应商降级」，不构成异源冗余；")
    print("     真正要消除相关失效必须引入**不同计费池/不同供应商**的路径。")
    print("  2) 对同一时刻必跑的 agent job 做**错峰**（jitter），避免同刻撞同一配额池。")
    print("  3) 把「共败」而非「单 job 失败」作为监控指标：")
    print("     单 job 失败率低但共败率高 ⇒ 系统实际可用性远低于表面数字。")
    print("  4) 脚本型 (no-agent) job 不消耗模型配额，是天然的异质成分——")
    print("     但它们与 agent job 共享同一调度器/网关，是**架构单点**，不是模型单点。")
    print("=" * W)
    return 0


if __name__ == "__main__":
    sys.exit(main())
