#!/usr/bin/env python3
"""
eval_cost_audit.py — 评估成本/采样预算层审计器 (本地 Hermes 实例)

审计本机 Hermes 真实数据，回答四个问题：
  Q1 本机 agent 评估类 cron 的 token 账单长什么样？(成本归因面)
  Q2 "每个样本都打分"(全量评判) 与 "分层采样" 的成本差是多少？
  Q3 本机是否存在"成本归因盲区"——即无法把账单按用途分线？
  Q4 自检：本审计器会不会自己 fail-open (报 0 问题但其实有问题)？

数据面：~/.hermes/state.db 的 session_model_usage 表 (8301 行真实记录)
        ~/.hermes/state/quota_breaker.json 的熔断状态
        ~/.hermes/cron/jobs.json 的 job 定义

★ 每个判据都必须可证伪：给出它的证据面与判别力(能否报出反例)。
★ 每条 PASS 都要能通过负控 —— 否则就是"美容式合规"。
"""
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict

HOME = os.path.expanduser("~")
DB = os.path.join(HOME, ".hermes/state.db")
JOBS = os.path.join(HOME, ".hermes/cron/jobs.json")
BREAKER = os.path.join(HOME, ".hermes/state/quota_breaker.json")

fails = []


def check(name, ok, detail="", neg=False):
    """neg=True 表示这是负控断言：真值应恒为 True，
    detail 是失败时要展示的证据，因此只在失败时打印。"""
    tag = "PASS" if ok else ("GAP" if not neg else "NEGCTRL-FAIL")
    if not ok:
        fails.append(f"{name} :: {detail}")
    print(f"  [{tag}] {name}" + (f"\n         {detail}" if detail and (not ok or not neg) else ""))
    return ok


# ── 1. 载入真实数据 ────────────────────────────────────────────────
if not os.path.exists(DB):
    print(f"FATAL: no state.db at {DB}")
    raise SystemExit(2)

con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
cur = con.cursor()

rows = cur.execute(
    "SELECT session_id, model, billing_provider, api_call_count, input_tokens,"
    " output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens,"
    " estimated_cost_usd, actual_cost_usd, cost_status, task, first_seen, last_seen"
    " FROM session_model_usage"
).fetchall()
con.close()

print(f"=" * 78)
print(f"Q1  本机账单画像   (session_model_usage, {len(rows)} 行)")
print("=" * 78)

by_model = defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "cache": 0, "sessions": set()})
by_task = defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "cache": 0, "sessions": set()})
by_class = defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "cache": 0, "n": 0})
cost_rows = []

for (sid, model, prov, calls, tin, tout, tcr, tcw, treason,
     est, act, cstatus, task, first, last) in rows:
    m = by_model[model]
    m["calls"] += calls or 0
    m["in"] += tin or 0
    m["out"] += tout or 0
    m["cache"] += tcr or 0
    m["sessions"].add(sid)

    t = by_task[task or "(unclassified)"]
    t["calls"] += calls or 0
    t["in"] += tin or 0
    t["out"] += tout or 0
    t["cache"] += tcr or 0
    t["sessions"].add(sid)

    # ★ 会话分类必须按 session_id 前缀，不能用 task 字段（task 是"用途"不是"来源"）
    cls = ("cron" if sid.startswith("cron_")
           else "delegate" if "delegat" in sid.lower()
           else "interactive")
    c = by_class[cls]
    c["calls"] += calls or 0
    c["in"] += tin or 0
    c["out"] += tout or 0
    c["cache"] += tcr or 0
    c["n"] += 1

    if est is not None or act is not None:
        cost_rows.append((sid, est, act, cstatus))

print(f"{'model':22s} {'calls':>7s} {'input':>13s} {'output':>11s} {'cache_read':>13s} {'sess':>6s}")
for model, d in sorted(by_model.items(), key=lambda x: -x[1]["in"]):
    print(f"{model[:22]:22s} {d['calls']:7d} {d['in']:13,d} {d['out']:11,d} "
          f"{d['cache']:13,d} {len(d['sessions']):6d}")

tot_in = sum(d["in"] for d in by_model.values())
tot_out = sum(d["out"] for d in by_model.values())
tot_cache = sum(d["cache"] for d in by_model.values())
tot_calls = sum(d["calls"] for d in by_model.values())
print(f"\nTOTAL calls={tot_calls:,}  input={tot_in:,}  output={tot_out:,}  cache_read={tot_cache:,}")
print(f"★ cache_read / input = {tot_cache / tot_in:.1f}x  "
      f"—— 任何以 input 为分母的成本占比都会把缓存命中漏掉 (口径陷阱)")

print()
print("按 task 字段分线 (账单用途归因):")
print(f"{'task':26s} {'calls':>7s} {'input':>13s} {'output':>11s} {'sess':>6s}")
for task, d in sorted(by_task.items(), key=lambda x: -x[1]["in"]):
    print(f"{task[:26]:26s} {d['calls']:7d} {d['in']:13,d} {d['out']:11,d} {len(d['sessions']):6d}")

print()
print("按会话来源分线 (★ 用 session_id, 不用 task):")
print(f"{'class':26s} {'calls':>7s} {'input':>13s} {'output':>11s} {'cache_read':>13s} {'rows':>6s}")
for cls, d in sorted(by_class.items(), key=lambda x: -x[1]["in"]):
    print(f"{cls:26s} {d['calls']:7d} {d['in']:13,d} {d['out']:11,d} {d['cache']:13,d} {d['n']:6d}")

print()
print("=" * 78)
print("Q2  全量评判 vs 分层采样的成本差 (本机真实 token 口径)")
print("=" * 78)

cron = by_class["cron"]
cron_calls, cron_in = cron["calls"], cron["in"]
cron_out, cron_cache = cron["out"], cron["cache"]
print(f"cron 会话数        : {cron['n']:,}")
print(f"cron api 调用数    : {cron_calls:,}")
print(f"cron input tokens  : {cron_in:,}")
print(f"cron output tokens : {cron_out:,}")
print(f"cron cache_read    : {cron_cache:,}")
print(f"cron 占比(input)   : {cron_in / tot_in * 100:.1f}% of all input tokens")
print(f"cron 占比(cache)   : {cron_cache / tot_cache * 100:.1f}% of all cache_read tokens")
print()
print("  分层采样情景 (同 token 口径):")
for rate in (1.0, 0.10, 0.05, 0.01):
    print(f"    sample_rate={rate:5.0%}  input={cron_in * rate:12,.0f}  "
          f"output={cron_out * rate:10,.0f}  cache_read={cron_cache * rate:12,.0f}")

print()
print("=" * 78)
print("Q3  成本归因盲区 (billing 无法按用途分线)")
print("=" * 78)

# 判据 A: cost_status 分布
statuses = defaultdict(int)
for sid, est, act, cstatus in cost_rows:
    statuses[cstatus or "(null)"] += 1
print("cost_status 分布:", dict(statuses))
known_cost = sum(v for k, v in statuses.items() if k in ("estimated", "actual", "known"))
total_cost = sum(statuses.values())
if total_cost:
    pct = known_cost / total_cost * 100
    check("Q3-A 账单有可归因的成本数值", pct >= 50,
          f"只有 {known_cost}/{total_cost} ({pct:.1f}%) 行有 known/estimated 成本，"
          f"其余 cost_status='unknown'/null —— 无法把账单按用途分线")

# 判据 B: ★ 严格版 —— task 取值必须真的表达"评估/评判用途"
#   触发来源类 task (approval/compression/vision/title_generation/background_review)
#   不是评估用途；只有 judge/eval/grade/bench 类才算。
EVAL_PURPOSE = re.compile(r"judge|eval|grade|verif|bench|scor|rubric", re.I)
eval_named = {t for t in by_task if EVAL_PURPOSE.search(t)}
print(f"\ntask 取值集合 ({len(by_task)}): {sorted(by_task)}")
print(f"★ 其中表达'评估用途'的: {sorted(eval_named) or '（无）'}")
check("Q3-B task 字段能区分'评测用途'与'触发来源'", len(eval_named) > 0,
      f"没有任何 task 取值表达'这是评估/评判用途'；"
      f"现有取值全是触发来源 (approval/vision/compression/...) —— "
      f"账单无法按'生产流量 vs 评估抽样'分线")

# 判据 C: 独立的 judge/eval 调用记录面
judge_pat = re.compile(r"judge|eval|grade|verif|bench|rubric", re.I)
judge_hits = sum(1 for r in rows if judge_pat.search(r[12] or "") or judge_pat.search(r[0] or ""))
check("Q3-C 存在独立的 judge/eval 调用记录面", judge_hits > 0,
      f"0 条记录带 judge/eval/grade/verif/bench/rubric 标记 —— "
      f"本机无法把'评估开销'从'生产开销'里分出来")

# 判据 D: 熔断器状态里的配额事件是否有成本属性
if os.path.exists(BREAKER):
    b = json.load(open(BREAKER, encoding="utf-8"))
    keys = sorted(b.keys())
    has_cost = any(k in b for k in ("cost_usd", "spend", "judge_cost", "eval_cost"))
    print(f"\nquota_breaker.json keys: {keys}")
    check("Q3-D 熔断器状态含成本维度", has_cost,
          f"quota_breaker.json 只有配额/健康维度 (fail_streak/paused_jobs/...)，"
          f"没有 cost/spend 字段 —— 配额耗尽能被发现，'烧了多少钱'不能")

print()
print("=" * 78)
print("Q4  自检：审计器自身的判别力 (负控)")
print("=" * 78)

# 负控 1: 伪造"所有 cost_status 都已知"的库 → Q3-A 判据应判 PASS
fake = [("s1", 1.0, 1.0, "actual")]
known = sum(1 for _, _, _, cs in fake if cs in ("estimated", "actual", "known"))
check("负控1 伪造满成本库时 Q3-A 判据应判 PASS", known == len(fake),
      f"known={known}/{len(fake)}", neg=True)

# 负控 2: ★ 负控2a —— 伪造"只有触发来源类 task"时，Q3-B 必须判 GAP
#   (这条抓的是本审计器自身的假阳性：approval/vision 等不算评估用途)
fake_src_only = {"approval", "vision", "compression", "title_generation", "background_review"}
fake_eval = {t for t in fake_src_only if EVAL_PURPOSE.search(t)}
check("负控2a 仅有触发来源类 task 时 Q3-B 判据应判 GAP", len(fake_eval) == 0,
      f"假阳性! eval_named={fake_eval}", neg=True)

# 负控 2b: 伪造"确实有 eval 用途 task"时，Q3-B 应判 PASS
fake_real = {"approval", "vision", "eval_batch"}
fake_eval2 = {t for t in fake_real if EVAL_PURPOSE.search(t)}
check("负控2b 存在 eval 用途 task 时 Q3-B 判据应判 PASS", len(fake_eval2) > 0,
      f"eval_named={fake_eval2}", neg=True)

# 负控 3: 伪造 judge 标记时 Q3-C 判据应判 PASS
check("负控3 伪造 judge 标记时 Q3-C 判据应判 PASS",
      bool(judge_pat.search("cron_x_judge_call")), "pattern failed on synthetic input", neg=True)

# 负控 4: ★ 会话分类判据 —— 伪造 session_id 前缀时必须正确分类
def classify(sid):
    return ("cron" if sid.startswith("cron_")
            else "delegate" if "delegat" in sid.lower()
            else "interactive")


check("负控4 会话分类对 cron 前缀正确",
      classify("cron_abc_20260101_010000") == "cron", "cron 前缀未识别", neg=True)
check("负控4b 会话分类对交互会话不误判为 cron",
      classify("20260426_144923_7d2ce9") == "interactive", "交互会话被误判", neg=True)

# 负控 5: 审计器必须真的读到数据行
check("负控5 审计器读到真实数据行", len(rows) > 100,
      f"只读到 {len(rows)} 行，审计结论不可信", neg=True)

print()
print("=" * 78)
print(f"审计结论: {len(fails)} 项 GAP")
for f in fails:
    print(f"  - {f}")
print("=" * 78)

sys.exit(1 if fails else 0)
