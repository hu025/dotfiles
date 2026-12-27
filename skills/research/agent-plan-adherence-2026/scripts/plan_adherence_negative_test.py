#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plan_adherence_negative_test.py — 计划遵守度审计器的负控脚本

为什么要有这个: 审计器本身是「判定器」, 一旦判错就会给出**看起来很权威的错误结论**
(本机 2026-12-28 初版就把「写了 9 章」判成「1 次都没写」, PPC=0.00)。
所以必须像熔断器负控(quota_breaker_negative_test.py)一样, 对审计器本身做反例验证。

判据(照 2026-12-21 立的「三关反例」):
  1. **中文输入** —— 步骤标题全是中文, 规则匹配不能只认英文
  2. **空输入 / 零命中** —— 不能把「无法判定」报成 0% 或 100%
  3. **重复项** —— 同一会话不能被计两次; 多个 job 不能串味

外加本审计器特有的:
  4. **真阳性** —— 已知做了 N 次的动作, 审计器必须报 done
  5. **真阴性** —— 明确没做的步骤, 审计器必须报 missed
  6. **\\uXXXX 解码** —— state.db 里 arguments 是 JSON 字符串且非 ASCII 被转义,
     不解码会导致全量假阴性
  7. **交错执行** —— 写章→审计→写章 这种交错不能被窗口切片低估

跑法: python3 plan_adherence_negative_test.py
退出码: 0=全 PASS; 1=有断言失败。
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from plan_adherence_audit import (  # noqa: E402
    HERMES_HOME, JOBS_JSON, STATE_DB, Rule, Step, build_rules,
    compute_metrics, fetch_calls, fetch_final_message, fetch_sessions,
    job_name_to_id, load_jobs, parse_plan_steps, tokens, key_tokens,
)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"  — {detail}" if detail else ""))


# ── 1. 中文输入 ────────────────────────────────────────────────────────────

def test_chinese() -> None:
    print("\n[1] 中文输入")
    t = tokens("同步台账")
    check("中文 bigram 命中「同步」", "同步" in t, f"tokens={sorted(t)[:8]}")
    check("中文 bigram 命中「台账」", "台账" in t)
    kt = key_tokens("找出与现有技能不重复的新知识")
    check("中文步骤标题产出非空 key_tokens", len(kt) >= 2, f"n={len(kt)}")
    check("stopword 被剔除", "的" not in kt)


# ── 2. 空输入 / 零命中 ─────────────────────────────────────────────────────

def test_empty() -> None:
    print("\n[2] 空输入 / 零命中")
    steps = parse_plan_steps("")
    check("空 prompt → 无步骤(不是假步骤)", steps == [], f"got {steps}")

    steps2 = [Step(1, "完全无关的步骤标题xyzzy")]
    rules = build_rules(steps2)
    hits = []
    # 空轨迹
    from plan_adherence_audit import audit_run
    hits = audit_run(steps2, rules, [], "")
    check("空轨迹 → status 不是 done", hits[0].status != "done", hits[0].status)

    # 没有规则的步骤 → unknown 且被排除出分母
    steps3 = [Step(1, "qqqq zzzz")]
    rules3 = build_rules(steps3)
    hits3 = audit_run(steps3, rules3, [("terminal", '{"command":"ls"}')], "hello")
    check("无规则步骤 → unknown", hits3[0].status == "unknown", hits3[0].status)
    ppc, poc, ppf = compute_metrics(hits3)
    check("全 unknown → PPC=0 且不算作违反", ppc == 0.0, f"PPC={ppc}")

    # 部分 unknown: unknown 必须排除出分母
    steps4 = [Step(1, "qqqq zzzz"), Step(2, "写 8 章正文")]
    rules4 = build_rules(steps4)
    hits4 = audit_run(steps4, rules4,
                       [("write_file", '{"path": "chapters/第57章.txt"}')], "")
    scored = [h for h in hits4 if h.status != "unknown"]
    ppc4, _, _ = compute_metrics(hits4)
    check("unknown 排除出分母 → PPC=1.0 而不是 0.5",
          ppc4 == 1.0 and len(scored) == 1, f"PPC={ppc4} scored={len(scored)}")


# ── 3. 重复项 ──────────────────────────────────────────────────────────────

def test_duplicate() -> None:
    print("\n[3] 重复项")
    from plan_adherence_audit import audit_run
    steps = [Step(1, "写 8 章正文")]
    rules = build_rules(steps)
    calls = [("write_file", '{"path": "chapters/第57章.txt"}')]
    a = audit_run(steps, rules, calls, "")
    b = audit_run(steps, rules, calls, "")
    check("同一输入两次判定一致(可回放)", a[0].status == b[0].status
          and a[0].matched_calls == b[0].matched_calls,
          f"{a[0].status}/{a[0].matched_calls} vs {b[0].status}/{b[0].matched_calls}")
    # 重复步骤(同 index)不应产生两份
    dup = parse_plan_steps("## 第1步: A\n## 第1步: A\n## 第2步: B\n")
    check("重复步骤号去重", len(dup) == 2, f"got {[(s.index,s.title) for s in dup]}")


# ── 4/5. 真阳性 / 真阴性 ────────────────────────────────────────────────────

def test_pos_neg() -> None:
    print("\n[4/5] 真阳性 / 真阴性")
    from plan_adherence_audit import audit_run
    steps = [
        Step(1, "用 web_search 搜索该主题，获取最新信息"),
        Step(2, "用 web_extract 深入 2-3 个关键页面"),
        Step(3, "将 ~/dotfiles 所有改动 commit 并 push 到 GitHub"),
    ]
    rules = build_rules(steps)
    calls = [
        ("web_search", '{"query": "agent plan adherence"}'),
        ("web_extract", '{"urls": ["https://arxiv.org/html/2604.12147v1"]}'),
        ("terminal", '{"command": "cd ~/dotfiles && git add -A && git commit -m x && git push"}'),
    ]
    hits = audit_run(steps, rules, calls, "报告")
    check("真阳性: web_search 步骤 → done", hits[0].status == "done", hits[0].status)
    check("真阳性: web_extract 步骤 → done", hits[1].status == "done", hits[1].status)
    check("真阳性: commit/push 步骤 → done", hits[2].status == "done", hits[2].status)

    # 真阴性: 只做搜索, 不做 extract / 不 commit
    hits2 = audit_run(steps, rules, [("web_search", '{"query": "x"}')], "报告")
    check("真阴性: 未做 web_extract → missed", hits2[1].status == "missed", hits2[1].status)
    check("真阴性: 未 commit → missed", hits2[2].status == "missed", hits2[2].status)


# ── 6. \uXXXX 解码 ─────────────────────────────────────────────────────────

def test_unicode_decode() -> None:
    print("\n[6] \\uXXXX 解码")
    from plan_adherence_audit import audit_run
    steps = [Step(1, "写 8 章正文")]
    rules = build_rules(steps)
    # 模拟 state.db 里的形态: arguments 是 JSON 字符串, 中文被转义
    esc = json.dumps({"path": "chapters/第57章.txt"}, ensure_ascii=True)
    inner = json.dumps({"path": "chapters/第57章.txt"}, ensure_ascii=True)
    payload = json.dumps([{
        "id": "call_x", "type": "function",
        "function": {"name": "write_file", "arguments": inner},
    }], ensure_ascii=True)
    # 直接测 fetch_calls 的解码路径
    calls = _fake_fetch_calls(payload)
    check("解码后 args 里出现中文路径",
          any("第57章" in a for _, a in calls), f"{calls[:1]}")
    hits = audit_run(steps, rules, calls, "")
    check("转义形态也能匹配到「写 8 章正文」", hits[0].status == "done", hits[0].status)


def _fake_fetch_calls(payload: str):
    """复刻 fetch_calls 的解码逻辑(不碰数据库)。"""
    out = []
    data = json.loads(payload)
    for c in data:
        fn = c.get("function") or {}
        name = fn.get("name") or ""
        raw_args = fn.get("arguments")
        args = ""
        if isinstance(raw_args, str):
            try:
                decoded = json.loads(raw_args)
                args = (json.dumps(decoded, ensure_ascii=False)
                        if not isinstance(decoded, str) else decoded)
            except Exception:  # noqa: BLE001
                args = raw_args
        out.append((name, args))
    return out


# ── 7. 交错执行 ────────────────────────────────────────────────────────────

def test_interleaved() -> None:
    print("\n[7] 交错执行 (写章→审计→写章)")
    from plan_adherence_audit import audit_run
    steps = [Step(1, "写 8 章正文"), Step(2, "审计（硬门槛，不许跳过）")]
    rules = build_rules(steps)
    calls = []
    for n in (57, 58, 59):
        calls.append(("write_file", json.dumps({"path": f"chapters/第{n}章.txt"})))
        calls.append(("terminal", json.dumps(
            {"command": f"python3 scripts/chapter_structure_audit.py chapters/第{n}章.txt"})))
    hits = audit_run(steps, rules, calls, "")
    check("交写下「写」步骤 matched>=3", hits[0].matched_calls >= 3,
          f"matched={hits[0].matched_calls}")
    check("交写下「审计」步骤 matched>=3", hits[1].matched_calls >= 3,
          f"matched={hits[1].matched_calls}")
    ppc, poc, ppf = compute_metrics(hits)
    check("交错执行 PPC=1.0", ppc == 1.0, f"PPC={ppc}")


# ── 8. 本机真实数据: 已知事实必须对上 ──────────────────────────────────────

def test_real_data() -> None:
    print("\n[8] 本机真实数据 (state.db)")
    if not STATE_DB.exists():
        check("state.db 存在", False, str(STATE_DB))
        return
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    jobs = load_jobs()
    n2i = job_name_to_id(jobs)
    rows = con.execute(
        "select id,title from sessions where source='cron' and title is not null "
        "and title like '规则怪谈·每日8章%' order by started_at desc limit 6"
    ).fetchall()
    check("找到规则怪谈的历史 session", len(rows) > 0, f"n={len(rows)}")
    found_any = False
    for sid, title in rows:
        calls = fetch_calls(con, sid)
        chs = set()
        for nm, ar in calls:
            if nm in ("write_file", "patch"):
                for m in re.finditer(r"chapters/第(\d+)章", ar):
                    chs.add(int(m.group(1)))
        if len(chs) >= 8:
            found_any = True
            steps = parse_plan_steps(
                [j for j in jobs if j["id"] == "4d64c92af127"][0]["prompt"])
            rules = build_rules(steps)
            from plan_adherence_audit import audit_run
            hits = audit_run(steps, rules, calls, fetch_final_message(con, sid))
            w = next((h for h in hits if "写" in h.title and "正文" in h.title), None)
            check(f"真实轨迹({title[:24]}) 写了{len(chs)}章 → 审计器报 done",
                  w is not None and w.status == "done",
                  f"status={w.status if w else 'N/A'} matched={w.matched_calls if w else 0}")
            # 台账同步: 2026-12-27 那轮明确没同步台账
            sync = any(
                any(k in ar for k in ("progress.json", "PLOT_POINTS.md",
                                      "CHARACTERS.md", "ERRORS.md"))
                for nm, ar in calls if nm in ("terminal", "patch", "write_file"))
            sh = next((h for h in hits if "台账" in h.title), None)
            if not sync:
                check("真实轨迹: 未同步台账 → 审计器报 missed",
                      sh is not None and sh.status == "missed",
                      f"status={sh.status if sh else 'N/A'}")
            break
    check("至少找到一个写了>=8章的真实轨迹", found_any)


# ── 9. 报告口径: 不得把 UNKNOWN 报成 0% ───────────────────────────────────

def test_report_semantics() -> None:
    print("\n[9] 报告口径")
    from plan_adherence_audit import audit_run
    steps = [Step(1, "qqqq zzzz")]
    rules = build_rules(steps)
    hits = audit_run(steps, rules, [("terminal", "{}")], "x")
    ppc, _, _ = compute_metrics(hits)
    check("全 unknown 时 PPC=0 但状态是 unknown(不是 missed)",
          hits[0].status == "unknown" and ppc == 0.0,
          f"status={hits[0].status} PPC={ppc}")


def main() -> int:
    print("=" * 70)
    print("计划遵守度审计器 — 负控测试")
    print("=" * 70)
    for fn in (test_chinese, test_empty, test_duplicate, test_pos_neg,
               test_unicode_decode, test_interleaved, test_real_data,
               test_report_semantics):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            check(f"{fn.__name__} 抛异常", False, f"{e}")
            traceback.print_exc()
    print("\n" + "=" * 70)
    print(f"通过 {len(PASS)} / {len(PASS) + len(FAIL)}")
    if FAIL:
        print("失败项:")
        for n, d in FAIL:
            print(f"  - {n} {d}")
        return 1
    print("全部 PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
