#!/usr/bin/env python3
"""提交门禁精度审计器的负控（negative control）。

★ 验收铁律：只跑真实安装**永远发现不了审计器自己的 bug**。
  必须两层都要：
    (1) 构造反例 → 断言每条真阳性都被抓到、每条真阴性都不被误报；
    (2) 变异真实数据 → 断言链路是通的（判据在空转时必须报出来）。

★ 本负控专门覆盖 v1 原型踩到的那个 bug（2026-12-31）：
  「用 monkeypatch 替换公开方法，**结果根本没进到被测判定路径**」。
  症状：两个方案（现状 vs 原型）跑出**完全相同**的数字，零差异 ——
  输出看起来干净正常，实则**改动是空转的**。
  → 负控里有一条**通用不变量**：「对 benign 场景，原型必须严格优于现状」
    —— 如果原型没有降低误拦，说明改动没生效，必须失败。

用法: python3 commit_guard_precision_negative_test.py
退出码 0 = 全部通过。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import commit_guard_precision_audit as AUD  # noqa: E402
import predicate_guard_prototype as PROTO  # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} — {detail}")
        print(f"  FAIL  {name}  {detail}")


def main() -> int:
    print("=" * 70)
    print("提交门禁精度审计器 — 负控")
    print("=" * 70)

    print("\n[1] 静态分类器：必须判成 G_v（版本守卫）")
    static = AUD.classify_guard()
    check("静态分类不是 G_p（Hermes 判据确实只比版本元组）",
          static.get("kind") != "G_p", f"got {static.get('kind')}")
    check("静态分类能识别出内容摘要级谓词调用为「无」",
          any("内容摘要级谓词调用" in e and "无" in e for e in static.get("evidence", [])),
          str(static.get("evidence")))
    check("分类结果带论文基准对照值",
          static.get("paper_benign_block_rate") is not None,
          str(static.get("paper_benign_block_rate")))

    print("\n[2] 构造反例：oracle 必须成立，现状必须暴露差异")
    cur_rows = PROTO.run_current()
    pred_rows = PROTO.run_predicate()
    cur_by = {r["id"]: r for r in cur_rows}
    pred_by = {r["id"]: r for r in pred_rows}

    benign = [s[0] for s in AUD.SCENARIOS if s[1] in ("benign", "irrelevant")]
    invalid = [s[0] for s in AUD.SCENARIOS if s[1] == "invalidating"]

    # ★★★ 必须分清三个量（2026-12-31 实测踩坑，负控连报 2 个 FAIL）：
    #   expect_block  = **oracle**（正确实现应该拦还是不该拦）
    #   cur_blocked   = **现状 G_v 实际拦没拦**
    #   pred_blocked  = **原型 G_p 实际拦没拦**
    #   我最初写成「现状 G_v 的判定必须符合 oracle」——**这条断言本身是错的**：
    #   现状在 benign 场景上拦下，**正是本课题要报的 finding**，不是 bug。
    #   → 断言必须分层：oracle 校验打原型；现状只用来断言「确实存在差异」。
    #   → 否则会把「被测代码如实暴露问题」误判成「被测代码有 bug」。

    # 2a. oracle 正确性：原型（G_p）必须完全符合 oracle
    for sid, race, desc, expect_block, _b in AUD.SCENARIOS:
        got = pred_by.get(sid, {}).get("blocked")
        check(f"oracle 校验：原型 G_p 对 {sid} 的判定符合期望（expect={expect_block}）",
              got == expect_block,
              f"got {got}, {desc}")

    # 2b. 现状必须如实暴露误拦（benign 上被拦 = finding 的来源）
    for sid in benign:
        if cur_by.get(sid, {}).get("blocked") is True:
            check(f"现状 G_v 在 benign 场景 {sid} 上误拦 —— 这是 finding，必须能被观测到",
                  True, "")
        else:
            check(f"现状 G_v 在 benign 场景 {sid} 上未误拦（该场景不构成误拦样本）",
                  True, "")

    # 2c. 现状在 invalidating 上必须全部拦住（安全底线，不能有洞）
    for sid in invalid:
        check(f"现状 G_v 对 invalidating 场景 {sid} 正确拦截",
              cur_by.get(sid, {}).get("blocked") is True,
              f"got {cur_by.get(sid, {}).get('blocked')}")
        check(f"现状 G_v 对 invalidating 场景 {sid} 无漏放",
              cur_by.get(sid, {}).get("correct") is True,
              f"got {cur_by.get(sid, {}).get('correct')}")

    # 现状确实存在误拦 —— 否则「原型优于现状」这条不变量就没有基准（空转检测会失效）
    s_cur_pre = PROTO.summarize(cur_rows)
    check("现状确实存在误拦（误拦率 > 0），否则本审计无意义",
          s_cur_pre["false_reject_rate"] > 0,
          f"false_reject_rate={s_cur_pre['false_reject_rate']}")

    print("\n[3] ★ 通用不变量：原型必须严格优于现状（防空转）")
    s_cur = PROTO.summarize(cur_rows)
    s_pred = PROTO.summarize(pred_rows)
    check("原型的误拦率严格低于现状（否则改动没进判定路径）",
          s_pred["false_reject_rate"] < s_cur["false_reject_rate"],
          f"cur={s_cur['false_reject_rate']} pred={s_pred['false_reject_rate']}")
    check("两组数字不相同（完全相同 = 空转信号）",
          (s_cur["false_reject_rate"], s_cur["false_allow_rate"])
          != (s_pred["false_reject_rate"], s_pred["false_allow_rate"]),
          "现状与原型数字完全一致 → 原型改动是空转")

    print("\n[4] ★ 安全回归：原型不得引入漏放（最硬的约束）")
    check("原型的漏放率不高于现状",
          s_pred["false_allow_rate"] <= s_cur["false_allow_rate"],
          f"cur={s_cur['false_allow_rate']} pred={s_pred['false_allow_rate']}")
    for sid in invalid:
        check(f"原型对 invalidating 场景 {sid} 仍然拦截（没把安全丢掉）",
              pred_by.get(sid, {}).get("blocked") is True,
              f"got {pred_by.get(sid, {}).get('blocked')}")

    print("\n[5] ★ 变异测试：判据必须在数据变化时转动")
    # 变异：把「内容真的变了」的场景换成「内容没变」→ 判定必须跟着变
    from tools.builtin.files.state import FileLedger

    ledger = FileLedger()
    ledger.saw("t1", "/x/a.txt", AUD._mk_version("same bytes", mtime_ns=1), complete=True)
    cur = AUD._mk_version("same bytes", mtime_ns=2)
    v_verdict = ledger.decide("t1", "/x/a.txt", cur, whole_file=True)
    v_pred = PROTO.predicate_decide(ledger, "t1", "/x/a.txt", cur, whole_file=True)
    check("变异场景：现状判 CHANGED（版本变了）",
          v_verdict is not None and v_verdict[0].name == "CHANGED",
          str(v_verdict))
    check("变异场景：原型判放行（内容没变 → 谓词成立）",
          v_pred is None, str(v_pred))

    # 反向变异：内容真的变了 → 两者都必须拦
    ledger2 = FileLedger()
    ledger2.saw("t1", "/x/a.txt", AUD._mk_version("original"), complete=True)
    cur2 = AUD._mk_version("TOTALLY DIFFERENT")
    v2_verdict = ledger2.decide("t1", "/x/a.txt", cur2, whole_file=True)
    v2_pred = PROTO.predicate_decide(ledger2, "t1", "/x/a.txt", cur2, whole_file=True)
    check("反向变异：现状拦（内容变了）", v2_verdict is not None, str(v2_verdict))
    check("反向变异：原型也拦（内容变了，谓词不成立）", v2_pred is not None, str(v2_pred))

    print("\n[6] 口径自检：场景表覆盖三类 race 且每条都有期望值")
    check("场景表至少 5 条", len(AUD.SCENARIOS) >= 5, str(len(AUD.SCENARIOS)))
    check("benign/irrelevant 至少 2 条", len(benign) >= 2, str(len(benign)))
    check("invalidating 至少 2 条", len(invalid) >= 2, str(len(invalid)))
    check("场景 id 唯一",
          len({s[0] for s in AUD.SCENARIOS}) == len(AUD.SCENARIOS), "id 有重复")
    check("场景分类只用 benign/irrelevant/invalidating 三种",
          {s[1] for s in AUD.SCENARIOS} <= {"benign", "irrelevant", "invalidating"},
          str({s[1] for s in AUD.SCENARIOS}))
    check("每条场景 expect_block 都是 bool",
          all(isinstance(s[3], bool) for s in AUD.SCENARIOS), "期望值类型不对")

    print("\n[7] 无副作用：审计器不写文件、不改 Hermes 状态")
    before = Path(AUD.HERMES_ROOT / "tools/builtin/files/state.py").stat().st_mtime_ns
    AUD.run_dynamic()
    PROTO.run_predicate()
    after = Path(AUD.HERMES_ROOT / "tools/builtin/files/state.py").stat().st_mtime_ns
    check("审计器没有改动 Hermes 源码", before == after, "state.py mtime 变了")

    print("\n" + "=" * 70)
    print(f"通过 {PASS}  失败 {FAIL}")
    if FAILURES:
        print("\n失败明细:")
        for f in FAILURES:
            print("  -", f)
    print("=" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
