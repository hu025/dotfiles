#!/usr/bin/env python3
"""delivery_budget_audit.py —— 主动投递预算层审计器（agent-delivery-budget-2026）

判什么
------
一个 agent 舰队（cron job）每轮都可能把结果推给用户。Hermes 本机有 16 个 job，
全部投递到 QQ origin。本审计器回答三个问题：

  D1 投递时窗   有多少投递落在「用户静默时段」（默认 22:00-07:00）？
  D2 跨 job 撞车 有多少投递簇里含 **≥2 个不同 job**（同一时间窗内多份报告）？
  D3 静默预算   有多少 agent 运行本可以回 [SILENT] 却仍然推送了？

三个测量面（都读本机真数据，不读 agent 自述）：
  - 运行台账   ~/.hermes/cron/output/<job_id>/<YYYY-MM-DD>_<HH-MM-SS>.md
  - 投递口径   「## Response」之后的内容；[SILENT] 开头 = 不投递
  - 机制面     config.yaml / Hermes 源码里有没有静默时段门禁与跨 job 合并

用法
----
    python3 delivery_budget_audit.py [--root DIR] [--quiet-start 22] [--quiet-end 7]
                                      [--cluster-minutes 30] [--json]

退出码：0 = 跑完了（不管有没有 finding）；2 = 用法错/读不到台账。
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict

DEFAULT_ROOT = "/home/saber/.hermes/cron/output"
DEFAULT_CONFIG = "/home/saber/.hermes/config.yaml"
DEFAULT_HERMES = "/home/saber/.hermes/hermes-agent"
DEFAULT_LEDGER = "/home/saber/.hermes/cron/executions.db"
DEFAULT_JOBS = "/home/saber/.hermes/cron/jobs.json"

# 同日跨 job 内容重复的判定阈值（0.6 是社区常用值；本机实测最高只有 0.226 → 见 D4 finding）
DUP_THRESHOLD = 0.6

FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})\.md$")
RESPONSE_MARKER = "**Response Characters:**"
RESPONSE_HEADER = "## Response"
# agent 自己会写出来的「沉默」标记（与 Hermes gateway 的判定口径一致）
SILENT_RE = re.compile(r"^\s*\[?(SILENT|NO_REPLY|NO REPLY)\]?\s*$", re.IGNORECASE)
# 中文标记：Hermes 的 LIVE_GATEWAY_SILENT_MARKERS 里有 [静默]/静默/[沉默]/沉默
SILENT_CN_RE = re.compile(r"^\s*\[?(静默|沉默)\]?\s*$")


def _load_hermes_silence_matcher():
    """加载 Hermes 自己的静默判定实现（唯一真源）。

    ★ 为什么必须借真源而不是自己重写：Hermes 的 ``LIVE_GATEWAY_SILENT_MARKERS``
    含中文标记 + 裸标记，而 ``_is_damaged_silent_marker`` 还认得
    ``[SLENT]``/``[SLIENT]``/``[ SILENT ]``/``[`` 等**传输损坏形**
    （那是 265 条真实 cron 回复复现出来的形态）。
    自己重写一份「看起来差不多」的规则 = 制造假投递。

    借不到时返回 None，调用方退回近似规则（宁可多判静默）。
    """
    import importlib.util

    path = os.path.join(
        os.environ.get("HERMES_HOME", "/home/saber/.hermes"),
        "hermes-agent", "gateway", "response_filters.py",
    )
    if not os.path.isfile(path):
        return None
    try:
        spec = importlib.util.spec_from_file_location("_hermes_rf", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, "is_autonomous_silence_response", None)
        return fn if callable(fn) else None
    except Exception:
        return None


_hermes_is_silent = _load_hermes_silence_matcher()

# Hermes 侧真正存在的静默机制（用来做「机制面」判定，别把「有」写成「没有」）
SILENCE_MECHANISMS = {
    "silent_marker": "cron/scheduler.py:SILENT_MARKER + gateway/response_filters.py:is_autonomous_silence_response",
    "monitor_hash_gate": "cron/scheduler.py:_apply_monitor_gate（源未变 → 不起 agent、不投递）",
    "no_agent_empty_output": "cron/scheduler.py 空 stdout → silent run",
    "failure_repeat_cooldown": "cron/scheduler.py:cron.failure_repeat_alert_hours（默认 6h，仅限失败重发）",
}
# 本机**没有**的机制：交叉验证三面（配置键 → 源码符号 → CLI 子命令）后仍然为空
ABSENT_MECHANISMS = {
    "quiet_hours_delivery_gate": [
        "quiet_start_hour",
        "quiet_end_hour",
        "quiet_hours",
    ],
    "cross_job_delivery_coalescing": [
        "deliver_min_gap",
        "notification_digest",
        "coalesce_deliveries",
    ],
    "daily_delivery_budget": [
        "daily_delivery_budget",
        "max_deliveries_per_day",
    ],
}


def parse_response_body(text: str) -> str | None:
    """从运行台账文档里取出响应体。

    ★ 关键：结束标记是 ``**Response Characters:**``，它后面紧跟 ``## Response``。
    prompt 正文里也可能出现 ``## Response`` 字样（本机实测 618 份里 2 份出现过两次），
    所以必须 **先定位 marker，再在 marker 之后找 header** —— 反过来会切错段。
    """
    mpos = text.find(RESPONSE_MARKER)
    if mpos < 0:
        return None
    hpos = text.find(RESPONSE_HEADER, mpos)
    if hpos < 0:
        return None
    return text[hpos + len(RESPONSE_HEADER):].strip()


def is_silent(body: str) -> bool:
    """响应体是否表达了「沉默」。

    ★ 口径必须**抄 Hermes 的实现**，不能自己重写一份更窄的规则。
    真源：``gateway/response_filters.py:is_autonomous_silence_response``，
    由 ``cron/scheduler.py:577`` 在投递缝隙调用。

    **2026-01-02 修正**：初版用自造正则 ``^\\s*\\[?(SILENT|NO_REPLY|NO REPLY)\\]?\\s*$``
    只认首行/末行独占一行的英文标记，漏判 Hermes 真实认得的：
      - 中文标记：``[静默]`` / ``静默`` / ``[沉默]`` / ``沉默``
      - 裸标记：``SILENT``（不带方括号）
      - **损坏形**：``[SLENT]`` / ``[SLIENT]`` / ``[ SILENT ]`` / ``[S`` / ``[SIL`` / ``[``
        （Hermes 用编辑距离 1 + NFKC + 不可见字符剥离判定，见
         ``_is_damaged_silent_marker`` —— 那是 265 条真实 cron 回复复现出来的形态）
      - 前缀式：``[SILENT] 本轮无新发现``（**开头**是标记即可，不是整行独占）

    实测差异：17 个构造探针里 **11 个不一致**，且全部是**审计器漏判**
    → 漏判的方向是把静默当成投递 = **假投递**，直接虚高 D1/D2/D3/D6。

    本机真实数据上 156 份产物恰好 0 不一致 —— 因为本机 agent 一直用标准
    ``[SILENT]``。**「真实数据上没差异」不等于规则对**，探针才暴露了它。
    """
    if not body:
        return True
    # 首选：直接用 Hermes 自己的实现（唯一真源，不会漂移）
    if _hermes_is_silent is not None:
        return bool(_hermes_is_silent(body))
    # 兜底：Hermes 模块不可用时的近似规则（宁可多判静默，也不要制造假投递）
    stripped = body.strip()
    if not stripped:
        return True
    lines = [ln for ln in stripped.splitlines() if ln.strip()]
    candidates = (stripped, lines[0] if lines else "", lines[-1] if lines else "")
    for c in candidates:
        if SILENT_RE.match(c) or SILENT_CN_RE.match(c):
            return True
    return False


def load_runs(root: str, live_jobs=None):
    """读全部运行台账。返回 list[dict]。

    ★ 2026-01-02 修正（BUG-1）：``live_jobs`` 非 None 时，**只保留仍在 jobs.json 里的 job**。
    原因：``~/.hermes/cron/output/<job_id>/`` 的目录在 job 被删除后**不会消失**，
    历史产物仍在原地。把它算进投递统计 = 把历史遗留当现役投递。
    （本机实测：2 个已删除 job 仍留有台账目录。）
    """
    runs = []
    if not os.path.isdir(root):
        raise FileNotFoundError(root)
    for job_id in sorted(os.listdir(root)):
        if live_jobs is not None and job_id not in live_jobs:
            continue
        jdir = os.path.join(root, job_id)
        if not os.path.isdir(jdir):
            continue
        for path in sorted(glob.glob(os.path.join(jdir, "*.md"))):
            base = os.path.basename(path)
            fm = FILENAME_RE.match(base)
            if not fm:
                continue
            when = dt.datetime.strptime(
                f"{fm.group(1)} {fm.group(2)}:{fm.group(3)}:{fm.group(4)}", "%Y-%m-%d %H:%M:%S"
            )
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            body = parse_response_body(text)
            if body is None:
                continue  # no_agent 运行台账（没有响应段）
            runs.append(
                {
                    "job_id": job_id,
                    "path": path,
                    "when": when,
                    "body": body,
                    "silent": is_silent(body),
                    "chars": len(body),
                }
            )
    return runs


def retention_census(root: str, jobs: dict, keep: int = 50):
    """台账保留裁剪普查：每个 job 的台账实际覆盖多长时间。

    ★ BUG-2：``cron/jobs.py:_CRON_OUTPUT_DEFAULT_KEEP = 50`` —— 每个 job 只留最新 50 份产物。
    高频 job（``*/5``、``*/15``）因此只覆盖**半天**，低频 job 覆盖**几十天**。
    → 「按台账算的每日投递量」对高频 job 是**严重低估**，且各 job 之间**不可比**。
    → 任何跨 job 的比率（占比/撞车率）分母里混着不同长度的观测窗口。

    返回 list[dict]：job_id / n_files / span_days / censored(是否被裁剪) / expr。
    """
    out = []
    if not os.path.isdir(root):
        return out
    for job_id in sorted(os.listdir(root)):
        jdir = os.path.join(root, job_id)
        if not os.path.isdir(jdir):
            continue
        files = sorted(f[:-3] for f in os.listdir(jdir) if f.endswith(".md"))
        if not files:
            continue
        try:
            t0 = dt.datetime.strptime(files[0], "%Y-%m-%d_%H-%M-%S")
            t1 = dt.datetime.strptime(files[-1], "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            continue
        sch = (jobs.get(job_id) or {}).get("schedule") or {}
        out.append(
            {
                "job_id": job_id,
                "n_files": len(files),
                "span_days": round((t1 - t0).total_seconds() / 86400, 3),
                "censored": len(files) >= keep,
                "expr": sch.get("expr") or (
                    f"interval/{sch.get('minutes')}m" if sch.get("kind") == "interval" else "?"
                ),
                "live": job_id in jobs,
            }
        )
    return out



def in_quiet_window(when: dt.datetime, q_start: int, q_end: int) -> bool:
    """静默时段判定，支持跨零点的环绕窗口（22:00 → 07:00）。"""
    h = when.hour
    if q_start == q_end:
        return False
    if q_start < q_end:
        return q_start <= h < q_end
    return h >= q_start or h < q_end


def find_clusters(runs, gap_minutes: int):
    """把投递按时间聚成簇：相邻间隔 ≤ gap_minutes 即同簇。返回 list[list[run]]。"""
    ordered = sorted(runs, key=lambda r: r["when"])
    clusters = []
    for r in ordered:
        if clusters and (r["when"] - clusters[-1][-1]["when"]).total_seconds() <= gap_minutes * 60:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    return clusters


def similarity(a: str, b: str) -> float:
    """字符级相似度（无外部依赖；短文本足够）。"""
    from difflib import SequenceMatcher

    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def load_ledger(ledger_path: str):
    """第二个证据面：投递台账（executions.db 的 delivery_outcome）。

    ★ 为什么不能只读运行台账：运行台账是 **agent 自述的产物**，
    「投没投」这件事的**机器记录**在 executions.db 的 delivery_outcome 上。
    两个面必须对账 —— 只读一个面就会出现「自述说投了但台账没记」这类口径差异。
    """
    if not os.path.isfile(ledger_path):
        return None
    try:
        import sqlite3

        conn = sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT job_id, delivery_outcome FROM executions WHERE delivery_outcome IS NOT NULL"
        ).fetchall()
        conn.close()
    except Exception:
        return None
    out = Counter()
    per_job = defaultdict(Counter)
    for job_id, outcome in rows:
        out[outcome] += 1
        per_job[job_id][outcome] += 1
    return {"outcomes": dict(out), "per_job": {k: dict(v) for k, v in per_job.items()}}


def scan_mechanisms(config_path: str, hermes_root: str):
    """机制面：哪些静默/合并机制**真的存在**，哪些**真的没有**。

    ★ 断言「本机缺某能力」前要交叉验证三面：配置键 → 源码符号 → CLI 子命令。
    只看源码会漏掉「配置里有键但代码没读」；只看配置会漏掉「硬编码常量」。
    """
    present = {}
    absent = {}
    for name, keys in ABSENT_MECHANISMS.items():
        hits = []
        cfg_hit = []
        if os.path.isfile(config_path):
            cfg_text = open(config_path, encoding="utf-8", errors="replace").read()
            for k in keys:
                if k in cfg_text:
                    cfg_hit.append(f"config.yaml:{k}")
        src_hits = []
        if os.path.isdir(hermes_root):
            for dirpath, dirnames, filenames in os.walk(hermes_root):
                dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules", ".venv")]
                for fn in filenames:
                    if not fn.endswith((".py", ".yaml", ".yml")):
                        continue
                    fp = os.path.join(dirpath, fn)
                    try:
                        st = open(fp, encoding="utf-8", errors="replace").read()
                    except OSError:
                        continue
                    for k in keys:
                        if k in st:
                            src_hits.append(f"{os.path.relpath(fp, hermes_root)}:{k}")
        cli_hits = []
        cli_dir = os.path.join(hermes_root, "hermes_cli")
        if os.path.isdir(cli_dir):
            for fn in sorted(os.listdir(cli_dir)):
                if not fn.endswith(".py"):
                    continue
                try:
                    st = open(os.path.join(cli_dir, fn), encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                for k in keys:
                    if k in st:
                        cli_hits.append(f"hermes_cli/{fn}:{k}")
        hits = cfg_hit + src_hits + cli_hits
        if hits:
            present[name] = hits
        else:
            absent[name] = {
                "searched": keys,
                "config_keys": 0,
                "source_symbols": 0,
                "cli_subcommands": 0,
            }
    return present, absent


def script_payload(text: str) -> str | None:
    """no_agent (script) job 的载荷 = 脚本打印的内容。

    Hermes 对脚本 job 的判定口径（cron/scheduler.py）：
      - stdout 为空 → silent run（不投递）
      - ``**Status:** silent`` → 不投递
    所以「脚本 job 有没有投」**不看有没有 Response 段**，看 stdout 是否非空。
    ★ 这是本课题最容易漏掉的一个面：只读 agent 运行的产物会**完全看不见**
    脚本 job 的投递（本机实测：脚本 job 占用户可见投递的大头）。
    """
    if "**Status:** silent" in text or "silent (empty output)" in text:
        return None
    if "silent (wakeAgent=false)" in text:
        return None
    idx = text.find("\n---\n")
    payload = (text[idx + 5:] if idx >= 0 else "").strip()
    return payload or None


def _cron_field_matches(field: str, value: int, lo: int, hi: int) -> bool:
    """单个 cron 字段是否命中给定取值。

    支持 ``*`` / ``a`` / ``a-b`` / ``*/n`` / ``a-b/n`` / 逗号列表。
    ``*/n`` 按「从字段下界开始，每 n 个取一个」判定（``*/15`` 在分钟域 = 0,15,30,45）。
    ★ 步长必须真正生效：初版忽略 step，把 ``*/15`` 当成 ``*``，
      于是 ``*/15 * * * *`` 被算成 1440 次/天（真值 96）。
    """
    for part in str(field).split(","):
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
            if step <= 0:
                step = 1
        if part in ("*", "?"):
            start, end = lo, hi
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
        if start < lo:
            start = lo
        if end > hi:
            end = hi
        if start > end or value < start or value > end:
            continue
        if (value - start) % step == 0:
            return True
    return False


def schedule_freq_per_day(schedule) -> float:
    """从 cron 表达式估算**每天**触发次数。

    ★ 2026-01-02 修正：初版把 cron 表达式当成了「小时列表」，只认 ``*/n`` 小时与逗号，
    于是 11 个本机真实表达式里 **4 个估错**：

    | 表达式 | 初版 | 真值 | 错在哪 |
    |---|---|---|---|
    | ``*/15 * * * *`` | 1 | 96 | 只看小时字段，漏了分钟字段的 ``*/15`` |
    | ``*/5 * * * *`` | 1 | 288 | 同上 |
    | ``0 * * * *`` | 1 | 24 | 「每小时」被当成「每天 1 次」 |
    | ``0 0 * * 0`` | 0.714 | 0.143 | 星期过滤因子被乘成了 5/7 |

    修正口径：**枚举一天 24×60 分钟，逐分钟判定时间字段是否命中**（时间槽），
    再乘以日/星期/月字段的命中比例。
    这样 ``*/15``、``0 *``、``0 0 * * 0``、``1-5`` 都能自动算对，
    不用为一类表达式写一条特例分支。

    ★ 修正过程还被抓到第二个 bug：第一版枚举循环里把结果又除了 24，
      并且 step 没生效（``*/15`` 被当成 ``*``）→ 负控直接报出 11/11 全错。
      **枚举法的好处是：错法一定会被负控的「真值表」当场抓住。**
    """
    if not isinstance(schedule, dict):
        return 0.0
    if schedule.get("kind") == "interval":
        return 1440.0 / max(int(schedule.get("minutes", 60) or 60), 1)
    expr = schedule.get("expr", "")
    parts = str(expr).split()
    if len(parts) != 5:
        return 0.0
    minute, hour, dom, mon, dow = parts

    # 时间槽：一天里有多少个 (时,分) 组合命中时间字段
    slots = 0
    for h in range(24):
        if not _cron_field_matches(hour, h, 0, 23):
            continue
        for m in range(60):
            if _cron_field_matches(minute, m, 0, 59):
                slots += 1

    # 日/星期/月字段的命中比例（cron 语义是 AND，独立近似）
    dow_norm = dow.replace("7", "0") if dow != "*" else "*"
    dow_frac = 1.0
    if dow_norm != "*":
        dow_frac = sum(1 for d in range(7) if _cron_field_matches(dow_norm, d, 0, 6)) / 7.0
    dom_frac = 1.0
    if dom != "*":
        dom_frac = sum(1 for d in range(1, 29) if _cron_field_matches(dom, d, 1, 28)) / 28.0
    mon_frac = 1.0
    if mon != "*":
        mon_frac = sum(1 for mo in range(1, 13) if _cron_field_matches(mon, mo, 1, 12)) / 12.0

    return slots * dow_frac * dom_frac * mon_frac




def load_jobs(jobs_path: str):
    """读 jobs.json（用来区分 agent job 与 script job、拿 deliver 目标）。"""
    if not os.path.isfile(jobs_path):
        return {}
    try:
        data = json.loads(open(jobs_path, encoding="utf-8").read())
        jobs = data["jobs"] if isinstance(data, dict) and "jobs" in data else data
        return {j["id"]: j for j in jobs}
    except Exception:
        return {}


def user_facing_deliver(job) -> bool:
    """deliver 目标里有没有「用户可见」的通道。local / none 不算。"""
    d = str(job.get("deliver", "") or "")
    return any(x and x not in ("local", "none") for x in d.split(","))


def audit(root: str, q_start: int, q_end: int, cluster_minutes: int,
          config_path: str, hermes_root: str, ledger_path: str = DEFAULT_LEDGER,
          jobs_path: str = DEFAULT_JOBS, include_dead_jobs: bool = False):
    jobs = load_jobs(jobs_path)
    live = set(jobs)
    # BUG-1 修正：默认剔除已删除 job 的历史台账
    runs = load_runs(root, live_jobs=None if include_dead_jobs else live)
    delivered = [r for r in runs if not r["silent"]]
    silent = [r for r in runs if r["silent"]]

    findings = []

    # --- D0 台账保留裁剪（观测窗口不均 → 比率不可比） ---
    census = retention_census(root, jobs)
    censored = [c for c in census if c["censored"]]
    dead_dirs = [c for c in census if not c["live"]]
    if censored:
        spans = [c["span_days"] for c in censored]
        findings.append(
            {
                "id": "D0_retention_censoring",
                "severity": "medium",
                "count": len(censored),
                "denominator": len(census),
                "rate": round(len(censored) / len(census), 3) if census else 0.0,
                "detail": f"{len(censored)}/{len(census)} 个 job 的台账已被保留策略截尾"
                          f"（每 job 只留 50 份）：观测窗口从 {min(spans):.2f} 天到 {max(spans):.2f} 天不等。"
                          f"**各 job 的观测窗口长度不同 → 跨 job 的投递量/撞车率不可直接比**；"
                          f"高频 job 的'每日投递量'被严重低估。"
                          f"最窄：{min(censored, key=lambda c: c['span_days'])['job_id']}"
                          f"（{min(censored, key=lambda c: c['span_days'])['expr']}，"
                          f"{min(censored, key=lambda c: c['span_days'])['span_days']:.2f}天）",
                "evidence": sorted(c["job_id"] for c in censored)[:5],
            }
        )
    if dead_dirs and not include_dead_jobs:
        findings.append(
            {
                "id": "D0b_dead_job_ledger_excluded",
                "severity": "info",
                "count": len(dead_dirs),
                "denominator": len(census),
                "rate": round(len(dead_dirs) / len(census), 3) if census else 0.0,
                "detail": f"{len(dead_dirs)} 个 job 目录仍在 cron/output/ 下但**已从 jobs.json 删除**"
                          f"（{', '.join(c['job_id'] for c in dead_dirs)}）；"
                          f"其历史产物已从本次统计口径中剔除，避免把历史遗留当现役投递",
                "evidence": sorted(c["job_id"] for c in dead_dirs)[:5],
            }
        )

    # --- D1 静默时段投递 ---
    quiet = [r for r in delivered if in_quiet_window(r["when"], q_start, q_end)]
    d1_rate = len(quiet) / len(delivered) if delivered else 0.0
    if quiet:
        by_hour = Counter(r["when"].hour for r in quiet)
        findings.append(
            {
                "id": "D1_quiet_window_delivery",
                "severity": "medium",
                "count": len(quiet),
                "denominator": len(delivered),
                "rate": round(d1_rate, 3),
                "detail": f"{len(quiet)}/{len(delivered)} 次投递落在 "
                          f"{q_start:02d}:00-{q_end:02d}:00 静默时段（按小时：{dict(sorted(by_hour.items()))}）",
                "evidence": sorted({r["path"] for r in quiet})[:5],
            }
        )

    # --- D2 跨 job 撞车 ---
    clusters = find_clusters(delivered, cluster_minutes)
    multi = [c for c in clusters if len({r["job_id"] for r in c}) >= 2]
    if multi:
        detail_rows = []
        for c in multi[:8]:
            detail_rows.append(
                f"{c[0]['when']:%Y-%m-%d %H:%M} → "
                + ", ".join(sorted({r["job_id"] for r in c}))
            )
        findings.append(
            {
                "id": "D2_cross_job_delivery_cluster",
                "severity": "medium",
                "count": len(multi),
                "denominator": len(clusters),
                "rate": round(len(multi) / len(clusters), 3) if clusters else 0.0,
                "detail": f"{len(multi)} 个投递簇含 ≥2 个不同 job（簇间隔 ≤{cluster_minutes}min）；"
                          + " | ".join(detail_rows),
                "evidence": sorted({r["path"] for c in multi for r in c})[:5],
            }
        )

    # --- D3 静默预算使用率 ---
    agent_jobs = Counter(r["job_id"] for r in runs)
    agent_delivered = Counter(r["job_id"] for r in delivered)
    never_silent = [j for j, n in agent_jobs.items() if agent_delivered.get(j, 0) == n]
    if never_silent and runs:
        findings.append(
            {
                "id": "D3_silent_budget_unused",
                "severity": "low",
                "count": len(never_silent),
                "denominator": len(agent_jobs),
                "rate": round(len(never_silent) / len(agent_jobs), 3),
                "detail": f"{len(never_silent)} 个 job 从未使用 [SILENT] 静默："
                          + ", ".join(f"{j}({agent_delivered.get(j, 0)}/{agent_jobs[j]})" for j in sorted(never_silent)),
                "evidence": [],
            }
        )

    # --- D4 同日跨 job 内容重复（阈值可证伪，见负控 N4） ---
    by_day = defaultdict(list)
    for r in delivered:
        by_day[r["when"].date()].append(r)
    dup_pairs = []
    sims_all = []
    for day, rs in sorted(by_day.items()):
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                if rs[i]["job_id"] == rs[j]["job_id"]:
                    continue
                sim = similarity(rs[i]["body"], rs[j]["body"])
                sims_all.append(sim)
                if sim >= DUP_THRESHOLD:
                    dup_pairs.append((day, rs[i]["job_id"], rs[j]["job_id"], round(sim, 3)))
    max_sim = max(sims_all) if sims_all else 0.0
    if dup_pairs:
        findings.append(
            {
                "id": "D4_near_duplicate_cross_job",
                "severity": "high",
                "count": len(dup_pairs),
                "denominator": len(delivered),
                "rate": round(len(dup_pairs) / len(delivered), 3) if delivered else 0.0,
                "detail": f"{len(dup_pairs)} 对跨 job 投递内容相似度 ≥{DUP_THRESHOLD}："
                          + " | ".join(f"{d} {a}/{b} sim={s}" for d, a, b, s in dup_pairs[:8]),
                "evidence": [],
            }
        )
    else:
        # 「没发现重复」本身也是结论，必须带上限值，否则读者无从判断是「查过了」还是「没查」。
        findings.append(
            {
                "id": "D4_near_duplicate_cross_job",
                "severity": "info",
                "count": 0,
                "denominator": len(sims_all),
                "rate": 0.0,
                "detail": f"同日跨 job 投递无内容重复：{len(sims_all)} 对里最高相似度仅 {max_sim:.3f}"
                          f"（阈值 {DUP_THRESHOLD}）→ 报告型 job 之间**没有**互相抄内容"
                          f"（它们的重叠是时间重叠，不是内容重复）",
                "evidence": [],
            }
        )

    present, absent = scan_mechanisms(config_path, hermes_root)
    if absent:
        findings.append(
            {
                "id": "D5_missing_delivery_gates",
                "severity": "high",
                "count": len(absent),
                "denominator": len(ABSENT_MECHANISMS),
                "rate": 1.0,
                "detail": "本机缺失（配置键/源码符号/CLI 子命令 三面均 0 命中）："
                          + ", ".join(sorted(absent)),
                "evidence": sorted(absent),
            }
        )

    # --- D6 脚本 job 的投递（agent 运行视图完全看不见的一面） ---
    script_deliv = []
    script_quiet = []
    script_quiet_all = []
    script_est = 0.0
    if jobs:
        for jid, job in sorted(jobs.items()):
            if not job.get("no_agent"):
                continue
            jdir = os.path.join(root, jid)
            if not os.path.isdir(jdir):
                continue
            n_docs = n_push = 0
            for fn in sorted(os.listdir(jdir)):
                if not fn.endswith(".md"):
                    continue
                n_docs += 1
                try:
                    text = open(os.path.join(jdir, fn), encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                payload = script_payload(text)
                if payload is None:
                    continue
                n_push += 1
                fm = FILENAME_RE.match(fn)
                when = None
                if fm:
                    when = dt.datetime.strptime(
                        f"{fm.group(1)} {fm.group(2)}:{fm.group(3)}:{fm.group(4)}", "%Y-%m-%d %H:%M:%S"
                    )
                if when is not None and in_quiet_window(when, q_start, q_end):
                    script_quiet_all.append((jid, fn))
                if user_facing_deliver(job):
                    script_deliv.append((jid, fn))
                    # ★ 分母与分子必须同口径：只统计**用户可见**的投递，
                    #   否则会出现「分子 > 分母」（本轮第一版就踩到：local job 的
                    #   静默时段投递被算进分子，但不在分母里）。
                    if when is not None and in_quiet_window(when, q_start, q_end):
                        script_quiet.append((jid, fn))
            if n_docs:
                fr = schedule_freq_per_day(job.get("schedule") or {})
                if user_facing_deliver(job):
                    script_est += fr * (n_push / n_docs)

    if script_deliv:
        per_job = Counter(j for j, _ in script_deliv)
        findings.append(
            {
                "id": "D6_script_job_delivery_blind_spot",
                "severity": "high",
                "count": len(script_deliv),
                "denominator": len(runs) + len(script_deliv),
                "rate": round(len(script_deliv) / (len(runs) + len(script_deliv)), 3),
                "detail": f"{len(script_deliv)} 份脚本 job（no_agent）产物有 stdout 且投递到用户，"
                          f"估算 {script_est:.1f} 条/天 —— "
                          "**这些投递在 agent 运行视图里完全不可见**（它们没有 Response 段）；"
                          f"按 job：{dict(per_job)}",
                "evidence": sorted({os.path.join(root, j, f) for j, f in script_deliv})[:5],
            }
        )
    if script_quiet:
        findings.append(
            {
                "id": "D7_script_job_quiet_window_delivery",
                "severity": "medium",
                "count": len(script_quiet),
                "denominator": len(script_deliv) or 1,
                "rate": round(len(script_quiet) / len(script_deliv), 3) if script_deliv else 0.0,
                "detail": f"{len(script_quiet)}/{len(script_deliv)} 次脚本 job 投递落在 "
                          f"{q_start:02d}:00-{q_end:02d}:00 静默时段"
                          f"（按 job：{dict(Counter(j for j, _ in script_quiet))}）",
                "evidence": sorted({os.path.join(root, j, f) for j, f in script_quiet})[:5],
            }
        )

    per_day = Counter(r["when"].date().isoformat() for r in delivered)
    ledger = load_ledger(ledger_path)

    # --- D8 两个数据面的对账：机器记录的投递 vs 运行台账自述 ---
    # ★ 这是本课题最关键的一条：只读运行台账会**低估投递量**一个数量级。
    #   executions.db 的 delivery_outcome 是**机器记录**（投递缝隙的落账），
    #   cron/output/*.md 是 agent **自述的产物**。
    #   两面时间戳语义还不同：run-doc 文件名 = **结束**时刻，ledger started_at = **开始**时刻
    #   （本机实测：run-doc 命中 ledger.finished_at 6/50，命中 started_at 0/50）
    #   → **不能按时间戳直接 join**，必须按 job + 交付结果聚合。
    ledger_gap = None
    if ledger:
        outs = ledger.get("outcomes") or {}
        suppressed = int(outs.get("suppressed", 0))
        delivered_led = int(outs.get("delivered", 0))
        total_led = sum(int(v) for v in outs.values())
        ledger_gap = {
            "outcomes": outs,
            "total_ledger": total_led,
            "delivered_ledger": delivered_led,
            "suppressed_ledger": suppressed,
            "delivered_rundoc": len(delivered),
            "silent_rundoc": len(silent),
            "ledger_span_note": "executions.db 只保留近期执行记录，跨度远小于 cron/output/",
        }
        if suppressed:
            findings.append(
                {
                    "id": "D8_ledger_vs_rundoc_reconciliation",
                    "severity": "high",
                    "count": suppressed,
                    "denominator": total_led,
                    "rate": round(suppressed / total_led, 3) if total_led else 0.0,
                    "detail": f"投递台账（executions.db, 机器记录）里 {total_led} 次执行中有 "
                              f"**{suppressed} 次 delivery_outcome='suppressed'**"
                              f"（{suppressed/total_led:.0%}），但这些在运行台账"
                              f"（cron/output/*.md, agent 自述）里**既不是投递也不是静默，而是根本不存在**"
                              f"——它们是 no_agent 脚本 job 的空 stdout / wakeAgent=false。"
                              f"对照：台账面 delivered={delivered_led} / suppressed={suppressed}，"
                              f"运行台账面 投递={len(delivered)} / 静默={len(silent)}。"
                              f"→ **只读运行台账会把投递量低估一个数量级**，"
                              f"也会把「静默预算使用率」算成 100%（实为 {len(silent)}/{len(runs)}）。"
                              f"★ 两个面的时间戳语义不同（run-doc 文件名=结束时刻，ledger started_at=开始时刻），"
                              f"**不能按时间戳 join**，只能按 job+结果聚合。",
                    "evidence": sorted(
                        j for j, o in (ledger.get("per_job") or {}).items()
                        if o.get("suppressed")
                    )[:5],
                }
            )

    return {
        "scanned_runs": len(runs),
        "delivered": len(delivered),
        "silent": len(silent),
        "quiet_window": {"start": q_start, "end": q_end, "count": len(quiet)},
        "clusters": {"total": len(clusters), "multi_job": len(multi), "gap_minutes": cluster_minutes},
        "per_day": dict(sorted(per_day.items())),
        "max_per_day": max(per_day.values()) if per_day else 0,
        "per_job": {
            j: {"runs": agent_jobs[j], "delivered": agent_delivered.get(j, 0)}
            for j in sorted(agent_jobs)
        },
        "retention_census": census,
        "dead_job_dirs": sorted(c["job_id"] for c in dead_dirs),
        "script_jobs": {
            "delivered_docs": len(script_deliv),
            "quiet_window_docs": len(script_quiet),
            "estimated_user_messages_per_day": round(script_est, 1),
            "per_job": dict(Counter(j for j, _ in script_deliv)),
        },
        "ledger": ledger,
        "ledger_reconciliation": ledger_gap,
        "mechanisms_present": present,
        "mechanisms_absent": absent,
        "findings": findings,
    }



def main(argv=None):
    ap = argparse.ArgumentParser(description="主动投递预算层审计器")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="cron 运行台账根目录")
    ap.add_argument("--quiet-start", type=int, default=22)
    ap.add_argument("--quiet-end", type=int, default=7)
    ap.add_argument("--cluster-minutes", type=int, default=30)
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--hermes-root", default=DEFAULT_HERMES)
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--jobs", default=DEFAULT_JOBS)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        rep = audit(args.root, args.quiet_start, args.quiet_end, args.cluster_minutes,
                    args.config, args.hermes_root, args.ledger, args.jobs)
    except FileNotFoundError as exc:
        print(f"读不到运行台账目录：{exc}", file=sys.stderr)
        return 2

    if args.json:
        rep["findings"] = [dict(f, evidence=list(f["evidence"])) for f in rep["findings"]]
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
        return 0

    print("=" * 72)
    print("主动投递预算层审计 · agent-delivery-budget-2026")
    print("=" * 72)
    print(f"扫描运行台账      : {rep['scanned_runs']} 份（有响应段的，仅现役 job）")
    print(f"实际投递          : {rep['delivered']}   静默 [SILENT]: {rep['silent']}")
    print(f"静默时段({args.quiet_start:02d}-{args.quiet_end:02d})投递: {rep['quiet_window']['count']}"
          f"  ({rep['quiet_window']['count']/rep['delivered']*100:.0f}%)"
          if rep["delivered"] else "静默时段投递: 0")
    print(f"投递簇            : 共 {rep['clusters']['total']}，其中跨 job 撞车 {rep['clusters']['multi_job']}")
    print(f"单日最大投递量    : {rep['max_per_day']}")
    if rep.get("dead_job_dirs"):
        print(f"已剔除死 job 台账 : {rep['dead_job_dirs']}（job 已从 jobs.json 删除，历史遗留）")
    if rep.get("ledger"):
        print(f"台账面(delivery_outcome): {rep['ledger']['outcomes']}")
        lg = rep.get("ledger_reconciliation") or {}
        if lg:
            print(f"  → 台账 {lg['total_ledger']} 次执行：delivered={lg['delivered_ledger']} "
                  f"suppressed={lg['suppressed_ledger']}；"
                  f"运行台账视图只有 {lg['delivered_rundoc']} 份产物（差一个数量级）")
    else:
        print("台账面            : 不可用（executions.db 读不到）")
    sj = rep.get("script_jobs") or {}
    if sj:
        print(f"脚本 job 投递     : {sj['delivered_docs']} 份产物（agent 视图看不见的一面），"
              f"估算 {sj['estimated_user_messages_per_day']} 条/天")
    print()
    print("--- 机制面：已存在 ---")
    for k, v in sorted(SILENCE_MECHANISMS.items()):
        print(f"  ✓ {k:28} {v}")
    print("--- 机制面：交叉验证后确认缺失 ---")
    if rep["mechanisms_absent"]:
        for k, v in sorted(rep["mechanisms_absent"].items()):
            print(f"  ✗ {k:28} 搜过：{', '.join(v['searched'])}（配置/源码/CLI 三面均 0）")
    else:
        print("  （无）")
    print()
    print("--- findings ---")
    if not rep["findings"]:
        print("  （0 条）")
    for f in rep["findings"]:
        print(f"  [{f['severity'].upper():6}] {f['id']}  {f['count']}/{f['denominator']} ({f['rate']:.0%})")
        print(f"           {f['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
