#!/usr/bin/env python3
"""Counter-example test suite for memory_conflict_audit.py.

Per the autonomous-self-improvement acceptance rule, running the auditor against
the REAL installation can never reveal the auditor's own bugs.  These fixtures
construct the inverse of every check and assert the auditor flips accordingly.

Each case states: given <input>, the auditor must report <expected code(s)>.

Run:  python3 test_memory_conflict_audit.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "memory_conflict_audit.py")

DELIM = "\n§\n"


def write_store(tmp, name, entries):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(DELIM.join(entries))
    return p


def run(args):
    r = subprocess.run([sys.executable, AUDIT] + args, capture_output=True, text=True)
    return r


def codes(report):
    return [f["code"] for f in report.get("findings", [])]


# --------------------------------------------------------------------------
# CASES
# --------------------------------------------------------------------------

CASES = []


def case(name, entries_by_store, expect_codes, expect_severity=None, verify=None,
         max_age=30, today="2026-12-24", expect_status=None):
    CASES.append(dict(name=name, stores=entries_by_store, expect=expect_codes,
                      severity=expect_severity, verify=verify, max_age=max_age,
                      today=today, status=expect_status))


# --- 1. clean, supersession-aware store -> ENFORCED, no confirmed findings ---
case(
    "clean_store_with_supersession_markers",
    {
        "MEMORY.md": [
            "Hermes版本：当前 v1.1.0（2026-12-24 实测）。",
            "Hermes版本：历史 v1.0.7，已被 v1.1.0 supersede（2026-12-19 实测）。",
            "本机无NVIDIA GPU，torch 已换 +cpu 版。",
        ]
    },
    expect_codes=[],
    expect_status="ENFORCED",
)

# --- 2. store with NO validity marker -> C1 CONFIRMED ---
case(
    "missing_validity_axis",
    {
        "MEMORY.md": [
            "本机硬件约束：内存仅 3.8GB。",
            "东方财富push2 API层被封。",
        ]
    },
    expect_codes=["VALIDITY_AXIS_MISSING"],
    expect_severity={"VALIDITY_AXIS_MISSING": "CONFIRMED"},
)

# --- 3. two CURRENT claims, same key, different value -> C2 CONFIRMED ---
case(
    "same_store_current_contradiction",
    {
        "MEMORY.md": [
            "主模型：minimax-m3（api.minimax.chat）。",
            "主模型：DeepSeek-Flash。",
        ]
    },
    expect_codes=["CONTRADICTION_SAME_STORE"],
    expect_severity={"CONTRADICTION_SAME_STORE": "CONFIRMED"},
)

# --- 4. cross-store contradiction -> C3 CONFIRMED ---
case(
    "cross_store_contradiction",
    {
        "MEMORY.md": ["主模型：minimax-m3。"],
        "USER.md": ["主模型：DeepSeek-Flash。"],
    },
    expect_codes=["CONTRADICTION_CROSS_STORE"],
    expect_severity={"CONTRADICTION_CROSS_STORE": "CONFIRMED"},
)

# --- 5. CURRENT vs HISTORICAL -> C4 CANDIDATE only, NOT a contradiction ---
case(
    "current_vs_historical_is_supersession_candidate",
    {
        "MEMORY.md": [
            "Hermes版本：**当前 v1.1.0**。",
            "Hermes版本：历史 v1.0.7。",
        ]
    },
    expect_codes=["SUPERSESSION_CANDIDATE"],
    expect_severity={"SUPERSESSION_CANDIDATE": "CANDIDATE"},
)

# --- 6. ground-truth verification catches a stale entry -> C7 CONFIRMED ---
case(
    "ground_truth_stale_detection",
    {
        "MEMORY.md": ["Hermes版本：**当前 v1.0.7**（2026-12-19 实测）。"]
    },
    verify={"hermes_version": {"needle": "v1.0.7", "current": "v1.1.0"}},
    expect_codes=["STALE_CONFIRMED"],
    expect_severity={"STALE_CONFIRMED": "CONFIRMED"},
)

# --- 7. ground-truth verification passes when store already matches ---
case(
    "ground_truth_fresh_passes",
    {
        "MEMORY.md": ["Hermes版本：**当前 v1.1.0**（2026-12-24 实测）。"]
    },
    verify={"hermes_version": {"needle": "v1.1.0", "current": "v1.1.0"}},
    expect_codes=[],   # only C1 VALIDITY_AXIS_MISSING is expected as CONFIRMED
)

# --- 8. invalidation orphan -> C5 CANDIDATE ---
case(
    "invalidation_orphan",
    {
        "MEMORY.md": [
            "《高武重生》《全球灾变》2026-12-09按用户要求彻底删除（含备份，不可恢复）。",
        ]
    },
    expect_codes=["INVALIDATION_ORPHAN"],
    expect_severity={"INVALIDATION_ORPHAN": "CANDIDATE"},
)

# --- 9b. category label reused for many values -> NOT a contradiction ---
# "用户偏好：" used for 3+ unrelated facts is a CATEGORY label, not a slot.
# Reporting it as a contradiction was a real false positive on the live store.
case(
    "category_label_reused_is_not_contradiction",
    {
        "USER.md": [
            "用户偏好（2026-09-21 更新）：要求套餐能力 100% 测通。",
            "用户偏好：人格以判断力为核心，不讨好式附和。",
            "用户偏好：不在回复中提及某个名字。",
            "用户偏好：偏好先尝试自主完成。",
        ]
    },
    expect_codes=["CATEGORY_LABEL_REUSED"],
    expect_severity={"CATEGORY_LABEL_REUSED": "CANDIDATE"},
)

# --- 10. date-stamped label resolves to the SAME key as the plain label ---
case(
    "date_stamped_label_same_key",
    {
        "USER.md": [
            "主模型：minimax-m3（api.minimax.chat）。",
            "主模型（2026-10-01 更新）：DeepSeek-Flash。",
        ]
    },
    expect_codes=["CONTRADICTION_SAME_STORE"],
    expect_severity={"CONTRADICTION_SAME_STORE": "CONFIRMED"},
)

# --- 12. word-boundary state marker: "ACTIVE" inside a word must NOT count ---
# MEMORY.md falsely passed C1 because "ACTIVE" appeared inside an unrelated
# token.  The marker must match on a word boundary.
case(
    "state_marker_needs_word_boundary",
    {
        "MEMORY.md": [
            "某工具参数：INTERACTIVE_MODE=true，SWITCH_ACTIVE=true。",
            "另一条无关事实：磁盘尚余 11G。",
        ]
    },
    expect_codes=["VALIDITY_AXIS_MISSING"],
    expect_severity={"VALIDITY_AXIS_MISSING": "CONFIRMED"},
)

# --- 13. entry documenting an ABSENCE is not stale ---
# "CLI目前断链" correctly reports the broken state; it must not be flagged as
# a stale assertion of a live value.
case(
    "absence_documenting_entry_is_not_stale",
    {
        "MEMORY.md": [
            "Agent Reach：上游 1.6.0。**CLI目前断链**（~/.local/bin/agent-reach → uv tools目录已被清），用前先readlink -f验证。",
        ]
    },
    verify={"agent_reach_cli": {"needle": "agent-reach", "current": "missing"}},
    expect_codes=[],
)

# --- 13b. "无法/无关" must NOT count as an absence cue ---
# Bare "无" matched inside 无法 ("cannot upgrade") and silently suppressed a
# REAL stale-version finding.  The absence cue must be a standalone 无.
case(
    "wu_inside_wu_fa_is_not_absence",
    {
        "MEMORY.md": [
            "Hermes版本：**当前 v1.0.7**（2026-12-19 实测）。限速时如实告知无法升级。",
        ]
    },
    verify={"hermes_version": {"needle": "v1.0.7", "current": "v1.1.0"}},
    expect_codes=["STALE_CONFIRMED"],
    expect_severity={"STALE_CONFIRMED": "CONFIRMED"},
)

# --- 15. two stores where the SECOND has a CURRENT/HISTORICAL split ---
# Regression: the C4 supersession check indexed into the WRONG store's entry
# list (a leaked loop variable), which crashed with IndexError on the second
# store.  It only showed up after a real fix created that exact shape.
case(
    "two_stores_second_has_current_historical_split",
    {
        "MEMORY.md": [
            "主模型：MiniMax-M3.1-Flash。",
            "另一条无关事实：磁盘尚余 11G。",
        ],
        "USER.md": [
            "Hermes版本：**当前 v1.1.0**。",
            "Hermes版本：历史 v1.0.7。",
        ]
    },
    expect_codes=["SUPERSESSION_CANDIDATE"],
    expect_severity={"SUPERSESSION_CANDIDATE": "CANDIDATE"},
)

# --- 16. same value, different prose -> NOT a conflict ---
# Two stores both saying "MiniMax-M3.1-Flash" but wording the sentence
# differently must not be reported as a contradiction.
case(
    "same_value_different_prose_is_not_conflict",
    {
        "MEMORY.md": ["主模型：MiniMax-M3.1-Flash，备模型=DeepSeek-Flash。两层机制。"],
        "USER.md": ["主模型：MiniMax-M3.1-Flash（2026-12-24 实测 config.yaml）。"],
    },
    expect_codes=[],
)

# --- 17. substring models must NOT be treated as agreeing ---
# "minimax-m3" and "minimax-m3.1-flash" are DIFFERENT models.
case(
    "substring_models_are_different",
    {
        "USER.md": [
            "主模型：minimax-m3。",
        ],
        "MEMORY.md": [
            "主模型：minimax-m3.1-flash。",
        ],
    },
    expect_codes=["CONTRADICTION_CROSS_STORE"],
    expect_severity={"CONTRADICTION_CROSS_STORE": "CONFIRMED"},
)

# --- 18. empty store must fail-open, never report "clean" ---
CASES.append(dict(name="empty_store_fails_open", stores={"MEMORY.md": []},
                  expect=[], severity=None, verify=None, max_age=30,
                  today="2026-12-24", status="NO_DATA", expect_exit=2))


# --- 9. stale-dated entry -> C6 CANDIDATE ---
case(
    "stale_dated_entry",
    {
        "MEMORY.md": [
            "某供应商状态：可用（2026-01-01 实测）。",
        ]
    },
    max_age=30,
    today="2026-12-24",
    expect_codes=["STALE_DATED"],
    expect_severity={"STALE_DATED": "CANDIDATE"},
)


def run_case(c):
    with tempfile.TemporaryDirectory() as tmp:
        args = []
        for name, entries in c["stores"].items():
            p = write_store(tmp, name, entries)
            args.append(f"{name}={p}")
        if c["verify"]:
            vp = os.path.join(tmp, "verify.json")
            with open(vp, "w", encoding="utf-8") as fh:
                json.dump(c["verify"], fh, ensure_ascii=False)
            args += ["--verify", vp]
        args += ["--max-age-days", str(c["max_age"]), "--today", c["today"], "--json"]
        r = run(args)
        want_exit = c.get("expect_exit")
        if want_exit is not None and r.returncode != want_exit:
            return False, f"exit={r.returncode} != expected {want_exit}; stderr={r.stderr.strip()[:200]}"
        if want_exit is None and r.returncode not in (0, 1):
            return False, f"exit={r.returncode} stderr={r.stderr.strip()[:300]}"
        try:
            rep = json.loads(r.stdout)
        except Exception as e:
            return False, f"bad json: {e}; out={r.stdout[:300]}"
        got = codes(rep)
        exp = c["expect"]
        missing = [x for x in exp if x not in got]
        if missing:
            return False, f"missing expected code(s) {missing}; got {got}"
        if c["severity"]:
            for code, sev in c["severity"].items():
                hit = [f for f in rep["findings"] if f["code"] == code]
                if not hit:
                    return False, f"no finding for {code}"
                for h in hit:
                    if h["severity"] != sev:
                        return False, f"{code} severity {h['severity']} != {sev}"
        if c["status"] and rep.get("status") != c["status"]:
            return False, f"status {rep.get('status')} != {c['status']}"
        return True, f"ok (codes={got}, status={rep.get('status')})"


def main():
    ok = 0
    fails = []
    for c in CASES:
        passed, msg = run_case(c)
        print(("PASS  " if passed else "FAIL  ") + c["name"] + "  -- " + msg)
        if passed:
            ok += 1
        else:
            fails.append((c["name"], msg))
    print()
    print(f"{ok}/{len(CASES)} cases passed")
    if fails:
        print("FAILURES:")
        for n, m in fails:
            print(f"  - {n}: {m}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
