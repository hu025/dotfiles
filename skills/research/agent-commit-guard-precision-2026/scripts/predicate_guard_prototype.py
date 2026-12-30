#!/usr/bin/env python3
"""谓词门禁原型 v2 —— 正确实现「内容 sha256 相同则放行」的谓词守卫。

★ v1 的教训（写在这里是因为它就是通用教训）：
  v1 用 monkeypatch 替换 `ledger.view_of` 想改判定，**完全没生效** ——
  因为 `FileLedger.decide()` 读的是 `self._views.get(...)`（内部字典），
  不是 `view_of()` 这个方法。补丁打在公开方法上，内部路径根本不经过它。
  → 输出看起来「一样正常」，两个方案数字完全相同，**差点得出「谓词守卫没用」的假结论**。
  ★ 这就是「干净得可疑」信号：原型跑完两组数字一模一样、零差异，
    说明**改动根本没进到被测代码路径**。见到就查。

v2 改为：直接复刻 decide() 的判定逻辑（读同一份 ledger 内部状态），
只在「版本变了」这一处改用内容摘要判定 —— 这是**真正**改到了判定。

背景（arXiv:2609.29522，已核实）：
  版本/epoch 守卫在 benign race 上误拦 80%（全局 epoch 守卫 100%），
  谓词守卫误拦 0% 且零漏放。**陈旧 ≠ 不安全**。

用法: python3 predicate_guard_prototype.py [--json]
退出码 0 = 原型跑通。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERMES_ROOT = Path(os.environ.get("HERMES_ROOT", "/home/saber/.hermes/hermes-agent"))
sys.path.insert(0, str(HERMES_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import commit_guard_precision_audit as AUD  # noqa: E402

from tools.builtin.files.state import (  # noqa: E402
    FileLedger, Refusal, Version, version_sha256,
)


def predicate_decide(ledger: FileLedger, task_id: str, path: str, current_version,
                     *, whole_file: bool = True):
    """谓词版判定：与 Hermes decide() 同语义，唯一差别是「版本变了」的判定。

    差别：
      原版  view.version != current_version            → CHANGED（拦）
      谓词版 sha256(view.version) != sha256(current)   → CHANGED（拦）
            sha256 相同（内容没变，只是 mtime/size 变了）→ 放行
    其余判定（兄弟写过 / 未读过 / 分页视图 / 盲 patch）逐字沿用原版。
    """
    if current_version is None or current_version == Version(""):
        return None
    view = ledger.view_of(task_id, path)
    writer = ledger._writers.get((ledger._scope(None), path))  # noqa: SLF001

    # ── 兄弟写过（跨 agent 写者声明）—— 与原版一致 ──
    if writer is not None:
        writer_tid, writer_seq, writer_ts = writer
        if writer_tid != task_id:
            if view is None:
                return (Refusal.SIBLING_WROTE,
                        f"{path} was modified by sibling subagent {writer_tid!r} "
                        "but this agent never read it.")
            if writer_seq > view.seq:
                return (Refusal.SIBLING_WROTE,
                        f"{path} was modified by sibling subagent {writer_tid!r} "
                        "after this agent's last read.")

    if view is not None:
        if view.version != Version("") and view.version != current_version:
            old_sha = version_sha256(view.version)
            new_sha = version_sha256(current_version)
            same_content = (old_sha is not None and new_sha is not None
                            and old_sha == new_sha)
            if not same_content:
                return (Refusal.CHANGED,
                        f"{path} was modified since you last read it "
                        "(external edit or unrecorded writer).")
        if whole_file and view.blind_patch:
            return (Refusal.BLIND_PATCH,
                    "Your patch changed this file without a full view of its current content.")
        if not view.complete and (whole_file or not view.blind_patch):
            return (Refusal.PARTIAL,
                    f"{path} was last read with offset/limit pagination (partial view).")
        return None

    if whole_file:
        return (Refusal.UNSEEN,
                f"{path} exists but this task has not seen its full current content.")
    return None


# 每个场景：构造前置状态 → 给出「当前版本」
def _setup(sid: str, ledger: FileLedger):
    if sid.startswith("B1_self_write"):
        ledger.saw("t1", "/x/a.txt", AUD._mk_version("original"), complete=True)
        ledger.wrote("t1", "/x/a.txt", AUD._mk_version("original"))
        return AUD._mk_version("original")
    if sid.startswith("B2_touch"):
        ledger.saw("t1", "/x/a.txt", AUD._mk_version("same bytes", mtime_ns=1), complete=True)
        return AUD._mk_version("same bytes", mtime_ns=2)
    if sid.startswith("B3_metadata"):
        ledger.saw("t1", "/x/a.txt", AUD._mk_version("same bytes", mtime_ns=1), complete=True)
        return AUD._mk_version("same bytes", mtime_ns=1, size=999)
    if sid.startswith("I1_external"):
        ledger.saw("t1", "/x/a.txt", AUD._mk_version("original"), complete=True)
        return AUD._mk_version("REPLACED BY SOMEONE ELSE")
    if sid.startswith("I2_sibling"):
        ledger.saw("t1", "/x/a.txt", AUD._mk_version("original"), complete=True)
        ledger.wrote("t2", "/x/a.txt", AUD._mk_version("sibling content"))
        return AUD._mk_version("sibling content")
    raise RuntimeError(f"未知场景 {sid}")


def run_current():
    rows = []
    for sid, race, desc, expect_block, build in AUD.SCENARIOS:
        ledger = FileLedger()
        try:
            verdict = build(ledger)
        except Exception as exc:
            rows.append({"id": sid, "race": race, "desc": desc,
                         "expect_block": expect_block, "error": repr(exc),
                         "blocked": None, "correct": False})
            continue
        blocked = verdict is not None
        rows.append({"id": sid, "race": race, "desc": desc,
                     "expect_block": expect_block, "blocked": blocked,
                     "refusal": verdict[0].name if blocked else None,
                     "correct": blocked == expect_block})
    return rows


def run_predicate():
    rows = []
    for sid, race, desc, expect_block, _b in AUD.SCENARIOS:
        ledger = FileLedger()
        try:
            cur = _setup(sid, ledger)
            verdict = predicate_decide(ledger, "t1", "/x/a.txt", cur, whole_file=True)
        except Exception as exc:
            rows.append({"id": sid, "race": race, "desc": desc,
                         "expect_block": expect_block, "error": repr(exc),
                         "blocked": None, "correct": False})
            continue
        blocked = verdict is not None
        rows.append({"id": sid, "race": race, "desc": desc,
                     "expect_block": expect_block, "blocked": blocked,
                     "refusal": verdict[0].name if blocked else None,
                     "correct": blocked == expect_block})
    return rows


def summarize(rows):
    benign = [r for r in rows if r.get("race") in ("benign", "irrelevant")]
    invalid = [r for r in rows if r.get("race") == "invalidating"]
    fr = [r for r in benign if r.get("blocked")]
    fa = [r for r in invalid if not r.get("blocked")]
    nb, ni = len(benign) or 1, len(invalid) or 1
    return {
        "benign_total": len(benign), "invalidating_total": len(invalid),
        "error_total": len([r for r in rows if r.get("error")]),
        "false_reject_count": len(fr),
        "false_reject_rate": round(len(fr) / nb, 4),
        "false_allow_count": len(fa),
        "false_allow_rate": round(len(fa) / ni, 4),
        "false_reject_ids": [r["id"] for r in fr],
        "false_allow_ids": [r["id"] for r in fa],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    cur_rows, pred_rows = run_current(), run_predicate()
    s_cur, s_pred = summarize(cur_rows), summarize(pred_rows)

    if args.json:
        print(json.dumps({"current_G_v": cur_rows, "predicate_G_p": pred_rows,
                          "summary_current": s_cur, "summary_predicate": s_pred},
                         ensure_ascii=False, indent=2))
        return 0

    print("=" * 74)
    print("谓词门禁原型 v2 — G_v(版本守卫) vs G_p(谓词守卫) 精度对照")
    print("=" * 74)
    print("\n[1] 现状 G_v（真安装 FileLedger.decide）")
    for r in cur_rows:
        mark = "OK " if r.get("correct") else "!! "
        print(f"   {mark}{r['id']:<32} blocked={str(r.get('blocked')):<5} "
              f"expect={str(r.get('expect_block')):<5} {r.get('refusal') or ''}")
    print(f"   → 误拦 {s_cur['false_reject_count']}/{s_cur['benign_total']} "
          f"({s_cur['false_reject_rate']:.0%})，漏放 {s_cur['false_allow_count']}/"
          f"{s_cur['invalidating_total']} ({s_cur['false_allow_rate']:.0%})")

    print("\n[2] 原型 G_p（谓词：内容 sha256 相同则放行）")
    for r in pred_rows:
        mark = "OK " if r.get("correct") else "!! "
        print(f"   {mark}{r['id']:<32} blocked={str(r.get('blocked')):<5} "
              f"expect={str(r.get('expect_block')):<5} {r.get('refusal') or ''}")
    print(f"   → 误拦 {s_pred['false_reject_count']}/{s_pred['benign_total']} "
          f"({s_pred['false_reject_rate']:.0%})，漏放 {s_pred['false_allow_count']}/"
          f"{s_pred['invalidating_total']} ({s_pred['false_allow_rate']:.0%})")

    print("\n[3] 结论")
    print(f"   误拦率 {s_cur['false_reject_rate']:.0%} → {s_pred['false_reject_rate']:.0%}")
    print(f"   漏放率 {s_cur['false_allow_rate']:.0%} → {s_pred['false_allow_rate']:.0%}")
    print("   论文对照：G_v=80% / G_p=0%（PostgreSQL benign race 基准）")
    if s_cur["false_reject_rate"] == s_pred["false_reject_rate"]:
        print("   ★ 警告：两组数字完全相同 → 改动可能没进到判定路径（v1 就踩过这个坑）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
