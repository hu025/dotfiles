#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiniMax 配额熔断器 + 主模型自动切换

背景（2026-12-13 实测）：
- MiniMax Token Plan 是**按模型分池**的脉冲型配额。同一把 key 下，
  DeepSeek-Flash / MiniMax-M4 可用时，MiniMax-M3.1-Flash / M3 / M2.7 / M2.5
  全部返回 2067「已达到 Token Plan 用量上限」（openai/v1 端点是 HTTP 402
  insufficient_balance_error，anthropic 端点是 HTTP 429 rate_limit_error）。
  → 探针必须探**当前主模型**，不能探别的模型。
- Hermes 原生已有被动兜底：主模型撞 rate_limit/billing 时指数退避冷却
  （60s→2min→…→最长4h），冷却期间留在 fallback 链上，到期自动切回主模型。
  见 agent/fallback_cooldown.py。
- 但被动兜底要**先撞一次墙**才生效，中间白烧 5 次重试 + 60s 退避。
  本脚本做**主动探测**，把发现时间从「撞墙后」提前到「最多 30 分钟内」。

本脚本做什么：
1. 探测当前主模型的实际端点（anthropic），并用 openai/v1 端点交叉验证。
2. 连续 N 轮都判定「配额耗尽」（不是瞬时抖动）→ 把 model.default 切到备用模型。
3. 主模型恢复 → 切回。
4. 配额耗尽期间，额外暂停重任务 cron（沿用旧行为）。

防误判（关键）：
- **双端点交叉**：一个端点超时/抖动、另一个正常 → 判定为「瞬时异常」，不切换。
- **连续失败计数**：单次失败不切换，需连续 FAIL_STREAK 轮（默认 2 轮 = 约 1 小时内确认）。
- **区分错误类型**：只对配额类（2067/2056/1008/429/402 insufficient_balance）判定耗尽；
  网络超时、5xx、鉴权错误不触发切换（鉴权错误要报警，不是换模型能解决的）。
- **切换要幂等**：写完立即回读确认，不一致就报警。

用法（no-agent cron，stdout 即投递内容）：
    python3 ~/.hermes/scripts/quota_circuit_breaker.py

退出码恒为 0（no-agent 模式下非 0 会被当任务失败）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERMES = Path.home() / ".hermes"
ENV_PATH = HERMES / ".env"
STATE_PATH = HERMES / "state" / "quota_breaker.json"

# ---------------------------------------------------------------- 配置

# 主备模型：主模型优先，备模型为同供应商不同计费池的 DeepSeek-Flash
PRIMARY_MODEL = "MiniMax-M3.1-Flash"
BACKUP_MODEL = "DeepSeek-Flash"
PRIMARY_PROVIDER = "custom:minimax"

# 连续几轮都判定配额耗尽才切换（防止瞬时抖动误切）
FAIL_STREAK = 2
# 连续几轮判定恢复才切回（防止来回震荡）
RECOVER_STREAK = 2
# 两次探测之间的最短间隔（秒），避免连续快速重复计费
PROBE_MIN_INTERVAL = 60

# 这些是**agent 型**重任务（一次跑几十次 LLM 调用），配额烧完时先暂停，避免反复撞墙失败。
# ★ 只列 agent 型（no_agent=False）任务。no-agent 脚本任务不烧 LLM 配额，暂停它们毫无意义。
# ★ 2026-12-13 修正：旧列表里的 4 个（自主研究/日报/周报/Daily Report）当时 enabled=false，
#   暂停它们是空操作；**2026-12-27 实测它们已全部 enabled=true 且都在跑**，
#   于是漏列的后果显现：那 4 个任务在熔断窗口里照原时间点跑、撞 429 整个 turn 白费。
# ★ 铁律：改这份名单后，必须拿 jobs.json 里 no_agent=False 的**全集**逐个对，
#   别凭「哪个最重」的印象挑。当前 agent 型全集 = 8 个（2026-12-27 实测）：
HEAVY_JOBS = [
    "4d64c92af127",   # 规则怪谈·每日8章 —— 每天 8 章，几十次 API 调用，最重
    "d471e349afac",   # 规则怪谈·每日上传 —— 也是 agent 型，每轮几十次调用。
                      #   12-26 熔断只暂停了写作 job、没暂停它 → 12-27 09:31 它照跑，
                      #   撞 429 整个 turn 白费（last_status=error）。熔断必须一起暂停。
    "63be879550de",   # 记忆系统·每周优化 —— agent 型，一轮较重
    "e3901dd36115",   # UAV Industry Daily Brief —— agent 型
    "b29c9543a141",   # 全网自主研究 —— 2026-12-27 加：每 4 小时一轮，web_search+web_extract
                      #   + 几十次工具调用，agent 型。漏列 → 12-27 00:04/04:01/08:02/12:02
                      #   四轮全部撞 429（4 份产物全是 RuntimeError 2067）。
    "f8a780d9a09c",   # Daily Evolution Report —— 2026-12-27 加：agent 型，08:30 一轮。
                      #   漏列 → 12-27 08:31 撞 429 白费。
    "0f5beb5eb306",   # 自主进化日报 —— 2026-12-27 加：agent 型，23:00 一轮。
    "0a7843dc81c7",   # 自主进化周报 —— 2026-12-27 加：agent 型，周日 23:00 一轮。
]

ANTHROPIC_URL = "https://api.minimax.chat/anthropic/v1/messages"
OPENAI_URL = "https://api.minimax.chat/v1/chat/completions"

# 配额类错误特征
QUOTA_PATTERNS = [
    "Token Plan", "用量上限", "insufficient_balance", "2056", "2067",
    "1008", "余额不足",
]


# ---------------------------------------------------------------- 工具

def read_key() -> str:
    if not ENV_PATH.exists():
        return ""
    for line in ENV_PATH.read_text(encoding="utf-8", errors="replace").split("\n"):
        if line.startswith("MINIMAX_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _is_quota_text(text: str) -> bool:
    low = text.lower()
    return any(p.lower() in low for p in QUOTA_PATTERNS)


def probe_anthropic(key: str, model: str) -> tuple[str, str]:
    """返回 (verdict, detail)。verdict: ok / quota / auth / transient"""
    payload = {"model": model, "max_tokens": 8,
               "messages": [{"role": "user", "content": "ping"}]}
    req = urllib.request.Request(
        ANTHROPIC_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read().decode("utf-8", "replace")
            if json.loads(body).get("content"):
                return "ok", "正常"
            return "transient", "HTTP 200 但无内容"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 401:
            return "auth", "401 鉴权失败"
        if e.code == 429:
            return ("quota", f"429 {body[:90]}") if _is_quota_text(body) else ("transient", f"429 {body[:90]}")
        if e.code == 402:
            return ("quota", f"402 {body[:90]}") if _is_quota_text(body) else ("transient", f"402 {body[:90]}")
        return "transient", f"HTTP {e.code} {body[:90]}"
    except Exception as e:
        return "transient", f"{type(e).__name__}: {e}"


def probe_openai(key: str, model: str) -> tuple[str, str]:
    """返回 (verdict, detail)。verdict: ok / quota / auth / transient"""
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}],
               "max_tokens": 8}
    req = urllib.request.Request(
        OPENAI_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read().decode("utf-8", "replace")
            try:
                choices = json.loads(body).get("choices")
            except Exception:
                return "transient", "HTTP 200 但响应无法解析"
            if choices:
                return "ok", "正常"
            # HTTP 200 + choices 为 null = chatcompletion_v2 的静默耗尽
            return "quota", "HTTP 200 但 choices 为空（静默耗尽）"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 401:
            return "auth", "401 鉴权失败"
        if e.code in (402, 429):
            return ("quota", f"HTTP {e.code} {body[:90]}") if _is_quota_text(body) \
                else ("transient", f"HTTP {e.code} {body[:90]}")
        return "transient", f"HTTP {e.code} {body[:90]}"
    except Exception as e:
        return "transient", f"{type(e).__name__}: {e}"


def probe_primary(key: str, model: str) -> tuple[str, str]:
    """双端点交叉探测主模型。

    只有一个端点判配额、另一个判 ok → 瞬时异常（端点抖动），不当作配额耗尽。
    两端点都判配额 → 配额确实耗尽。
    """
    a_v, a_d = probe_anthropic(key, model)
    o_v, o_d = probe_openai(key, model)
    if a_v == "ok" or o_v == "ok":
        return "ok", f"可用（anthropic={a_v}, openai={o_v}）"
    if a_v == "quota" and o_v == "quota":
        return "quota", f"两端点均配额耗尽（anthropic: {a_d} | openai: {o_d}）"
    if a_v == "auth" or o_v == "auth":
        return "auth", f"鉴权失败（anthropic: {a_d} | openai: {o_d}）"
    return "transient", f"瞬时异常，非配额（anthropic: {a_d} | openai: {o_d}）"


# ---------------------------------------------------------------- 状态

def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"mode": "primary", "fail_streak": 0, "recover_streak": 0,
            "last_probe": 0, "paused_jobs": [], "since": None, "last_switch": None}


def save_state(st: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def current_primary() -> str:
    """读 config.yaml 里当前的 model.default。"""
    try:
        out = subprocess.run(["hermes", "config", "get", "model.default"],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        return out
    except Exception:
        return ""


def set_primary(model: str) -> tuple[bool, str]:
    """切换主模型。返回 (成功, 详情)。写完立即回读确认。"""
    try:
        r = subprocess.run(["hermes", "config", "set", "model.default", model],
                           capture_output=True, text=True, timeout=120)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    if r.returncode != 0:
        return False, (r.stdout + r.stderr).strip()[:160]
    now = current_primary()
    if now != model:
        return False, f"写入后回读不一致：期望 {model}，实际 {now!r}"
    return True, f"已切换到 {model}（回读确认）"


# ---------------------------------------------------------------- cron 暂停

def job_paused(job_id: str) -> bool:
    r"""这个 job 当前是不是 paused。

    ★ 2026-12-15 修复（实测 bug）：
      旧实现用 `re.split(r"\\n\\s{2}[0-9a-f]{12} \[", out)` 切块再 `b.startswith(job_id)`，
      但 split 的分隔符**包含 job id 本身**，切完每块开头是 `'paused]'`，
      `startswith(job_id)` 永远 False → **job_paused() 对所有 job 都返回 False**。
      后果：熔断时暂停正常（`not job_paused(...)` 恒真），但**恢复时
      `if job_paused(jid) and resume(jid)` 恒跳过 → 重任务 cron 永久停在 paused**。
      现改为直接按行匹配 `^\\s*<job_id>\\s+\[(\w+)\]`。
    """
    try:
        out = subprocess.run(["hermes", "cron", "list"], capture_output=True,
                             text=True, timeout=90).stdout
    except Exception:
        return False
    for line in out.split("\n"):
        m = re.match(r"^\s*" + re.escape(job_id) + r"\s+\[(\w+)\]", line)
        if m:
            return m.group(1).lower() == "paused"
    return False


def pause(job_id: str) -> bool:
    try:
        r = subprocess.run(["hermes", "cron", "pause", job_id], capture_output=True,
                           text=True, timeout=90)
        return r.returncode == 0
    except Exception:
        return False


def resume(job_id: str) -> bool:
    try:
        r = subprocess.run(["hermes", "cron", "resume", job_id], capture_output=True,
                           text=True, timeout=90)
        return r.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------- 主流程

def main() -> int:
    key = read_key()
    if not key:
        print("⚠️ 未找到 MINIMAX_API_KEY，无法探测")
        return 0

    st = load_state()
    now = time.time()

    # 限流：两次探测之间至少间隔 PROBE_MIN_INTERVAL
    if now - float(st.get("last_probe") or 0) < PROBE_MIN_INTERVAL:
        return 0  # 静默：限流保护，不推送
    st["last_probe"] = now

    active = current_primary() or PRIMARY_MODEL
    in_backup = active == BACKUP_MODEL

    # 探测对象：主模型（无论当前跑的是谁，都探主模型的健康度）
    verdict, detail = probe_primary(key, PRIMARY_MODEL)
    st["last_verdict"] = verdict
    st["last_detail"] = detail

    if verdict == "quota":
        st["fail_streak"] = int(st.get("fail_streak") or 0) + 1
        st["recover_streak"] = 0
    elif verdict == "ok":
        st["recover_streak"] = int(st.get("recover_streak") or 0) + 1
        st["fail_streak"] = 0
    else:  # transient / auth —— 不计入任何一侧，保持现状
        pass

    # ---------------- 主模型不可用 → 切到备模型 ----------------
    if verdict == "quota" and st["fail_streak"] >= FAIL_STREAK:
        ok, msg = (True, "")
        switched = False
        if not in_backup:
            ok, msg = set_primary(BACKUP_MODEL)
            switched = True
            failed_rounds = st["fail_streak"]
            st["mode"] = "backup"
            st["since"] = time.strftime("%Y-%m-%d %H:%M")
            st["last_switch"] = time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            # 已在备模型（可能是本脚本之前切的，也可能是用户手动设的）
            # → 状态文件要跟实况对齐，否则恢复侧会误判「没在备模型」
            if st.get("mode") != "backup":
                st["mode"] = "backup"
                st["since"] = time.strftime("%Y-%m-%d %H:%M")

        # ★★ 2026-12-27 修复：暂停重任务必须**独立于「是否切换了模型」**。
        #   旧逻辑把 pause 塞在 `not in_backup` 分支里 → 一旦已经在备模型上
        #   （in_backup=True），后续每一轮 quota 判定都走「无需切换」而**从不暂停**。
        #   实测后果：12-27 11:00~14:46 连续 54 轮判定「配额耗尽」，
        #   中间研究/日报/Daily Report 照原时间点跑、每轮撞 429 整个 turn 白费。
        paused = []
        for jid in HEAVY_JOBS:
            if not job_paused(jid) and pause(jid):
                paused.append(jid)
        # 已暂停列表要保留历史（恢复侧要靠它 + 全量 HEAVY_JOBS 一起 resume）
        st["paused_jobs"] = list(dict.fromkeys(list(st.get("paused_jobs") or []) + paused))
        save_state(st)
        if switched:
            if ok:
                print(f"⚠️ 主模型 {PRIMARY_MODEL} 连续 {failed_rounds} 轮配额耗尽")
                print(f"   {detail}")
                print(f"✅ {msg}")
                print(f"   已暂停 {len(paused)} 个重任务 cron，主模型恢复后自动切回并恢复。")
                for jid in paused:
                    print(f"     • {jid}")
            else:
                print(f"❌ 切换主模型失败：{msg}")
                print(f"   仍以 {active} 运行（Hermes 原生 fallback 链会兜底）")
        else:
            # 已在备模型：不再重复报「切了」，只报「仍在耗尽 + 暂停了谁」
            if paused:
                print(f"⚠️ 主模型 {PRIMARY_MODEL} 仍配额耗尽，已在备模型 {BACKUP_MODEL} 上运行")
                print(f"   本轮新增暂停 {len(paused)} 个重任务 cron（此前未暂停）：")
                for jid in paused:
                    print(f"     • {jid}")
            else:
                print(f"⚠️ 主模型 {PRIMARY_MODEL} 仍配额耗尽，已在备模型 {BACKUP_MODEL} 上运行")
                print(f"   {detail}")
                print(f"   重任务 cron 已全部处于暂停状态，无需重复暂停。")
        return 0

    # ---------------- 主模型恢复 → 切回 ----------------
    if verdict == "ok" and in_backup and st["recover_streak"] >= RECOVER_STREAK:
        ok, msg = set_primary(PRIMARY_MODEL)
        resumed = []
        if ok:
            # ★ 扫全量 HEAVY_JOBS，不只依赖 st["paused_jobs"]：
            #   状态文件里的列表可能因熔断期间的其他轮次被清空，导致重任务永久 paused。
            for jid in dict.fromkeys(list(st.get("paused_jobs") or []) + list(HEAVY_JOBS)):
                if job_paused(jid) and resume(jid):
                    resumed.append(jid)
        recovered_rounds = st["recover_streak"]
        st["mode"] = "primary"
        st["paused_jobs"] = []
        st["since"] = None
        st["fail_streak"] = 0
        st["recover_streak"] = 0
        st["last_switch"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_state(st)
        if ok:
            print(f"✅ 主模型 {PRIMARY_MODEL} 已恢复（连续 {recovered_rounds} 轮正常）")
            print(f"   {msg}")
            print(f"   已恢复 {len(resumed)} 个重任务 cron")
            for jid in resumed:
                print(f"     • {jid}")
        else:
            print(f"❌ 切回主模型失败：{msg}")
        return 0

    save_state(st)

    # ---------------- 常态输出 ----------------
    if verdict == "quota":
        print(f"⚠️ 主模型 {PRIMARY_MODEL} 配额耗尽（第 {st['fail_streak']}/{FAIL_STREAK} 轮确认）")
        print(f"   {detail}")
        if in_backup:
            print(f"   当前已在备模型 {BACKUP_MODEL} 上运行，无需切换")
        else:
            print(f"   再连续 {FAIL_STREAK - st['fail_streak']} 轮确认后切换到 {BACKUP_MODEL}")
    elif verdict == "ok":
        # 完全正常且已在主模型 → 静默（stdout 空 = 不推送，避免每15分钟刷屏）
        if in_backup:
            print(f"✅ {PRIMARY_MODEL} 已恢复，等待切回确认"
                  f"（{st['recover_streak']}/{RECOVER_STREAK} 轮）")
    elif verdict == "auth":
        print(f"❌ 鉴权失败，不做模型切换（换模型解决不了 key 问题）：{detail}")
    else:
        print(f"⚠️ 探测结果不确定（按瞬时异常处理，不切换）：{detail}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
