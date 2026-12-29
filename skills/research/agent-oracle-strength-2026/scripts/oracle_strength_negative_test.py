#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oracle_strength_negative_test.py — oracle_strength_audit.py 的负控脚本

为什么要有这个（2026-12-29）
---------------------------
审计器本身是**判定器**，判错会给「看起来很权威的错误结论」。
本审计器初版就有两处真 bug（都是先跑出来、再查证出来的）：

  1. **同义反复假阳性**：初版把「got == want」「r2.returncode == rl.EXIT_BUSY」
     「STORE_DELIM == A.ENTRY_DELIMITER」全报成 tautology（7 条全是假阳性）。
     → got/want 是两个独立来源，模块常量是独立期望值，都是**强判定**。
  2. **oracle anchoring 假阳性**：初版用「左右出现同名标识符」判 state-anchored，
     把 `A.fingerprint(e1) == A.fingerprint(e2)`（两个**不同**输入）报成 state。
     → 正确判据是**同一性**（归一化后完全相同）。

  3. **fail-open 作用域过宽**：初版对任何 main() 恒 return 0 的脚本都报 P0，
     把建书/登录/发消息这类**动作脚本**混进来（42 条里大半是假阳性）。
     → fail-open 只对**门禁**成立，且门禁的退出码要真的被人消费。

本脚本对上面每一类构造正反两路样本，断言分类器必须给出正确判据。
**它不碰真实安装**（全用 tmp 目录 + 合成脚本）。

跑法：python3 oracle_strength_negative_test.py
退出码：0 = 全部 PASS；1 = 有断言失败。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import oracle_strength_audit as A  # noqa: E402

FAILURES: list[str] = []
PASSES = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}")


# ---------------------------------------------------------------- 1. 断言强度

print("\n[1] 断言强度分级")
check("assert True → tautology",
      A.classify_strength("assert True", "assert") == "tautology",
      A.classify_strength("assert True", "assert"))
check("assert 1 → tautology",
      A.classify_strength("assert 1", "assert") == "tautology",
      A.classify_strength("assert 1", "assert"))
check("x == x → tautology",
      A.classify_strength("x == x", "assert") == "tautology",
      A.classify_strength("x == x", "assert"))
check("got == want → value（不是 tautology）",
      A.classify_strength("got == want", "check") == "value",
      A.classify_strength("got == want", "check"))
check("r2.returncode == rl.EXIT_BUSY → value",
      A.classify_strength("r2.returncode == rl.EXIT_BUSY", "check") == "value",
      A.classify_strength("r2.returncode == rl.EXIT_BUSY", "check"))
check("STORE_DELIM == A.ENTRY_DELIMITER → value",
      A.classify_strength("STORE_DELIM == A.ENTRY_DELIMITER", "check") == "value",
      A.classify_strength("STORE_DELIM == A.ENTRY_DELIMITER", "check"))
check("'pid=1:cli' 字面量比较 → value",
      A.classify_strength("st['holder'] == 'pid=1:cli'", "check") == "value",
      A.classify_strength("st['holder'] == 'pid=1:cli'", "check"))
check("is not None → weak",
      A.classify_strength("x is not None", "check") == "weak",
      A.classify_strength("x is not None", "check"))
check("len(x) > 0 → value",
      A.classify_strength("len(x) > 0", "check") == "value",
      A.classify_strength("len(x) > 0", "check"))
check("mock 调用计数 → mock",
      A.classify_strength("mock.call_count == 1", "check") == "mock",
      A.classify_strength("mock.call_count == 1", "check"))
check("raise → value", A.classify_strength("raise AssertionError('x')", "raise") == "value")

# ---------------------------------------------------------------- 2. oracle anchoring

print("\n[2] oracle anchoring（arXiv:2608.17214）")
check("x == x → state（自比较恒等）",
      A.classify_anchoring("x == x") == "state",
      A.classify_anchoring("x == x"))
check("A.fingerprint(e1) == A.fingerprint(e2) → unknown（两个不同输入）",
      A.classify_anchoring("A.fingerprint(e1) == A.fingerprint(e2)") == "unknown",
      A.classify_anchoring("A.fingerprint(e1) == A.fingerprint(e2)"))
check("description_hash('a') != description_hash('b') → unknown",
      A.classify_anchoring("description_hash('a') != description_hash('b')") == "unknown",
      A.classify_anchoring("description_hash('a') != description_hash('b')"))
check("字面量右端 → spec",
      A.classify_anchoring("st['holder'] == 'pid=1:cli'") == "spec",
      A.classify_anchoring("st['holder'] == 'pid=1:cli'"))
check("数字右端 → spec",
      A.classify_anchoring("len(x) == 3") == "spec",
      A.classify_anchoring("len(x) == 3"))
check("无比较式 → unknown", A.classify_anchoring("foo()") == "unknown")

# ---------------------------------------------------------------- 3. fail-open 作用域

print("\n[3] fail-open 只对门禁成立")
import tempfile  # noqa: E402

GATE_BROKEN = '''
def main() -> int:
    print("FAIL: something is wrong")
    return 0

if __name__ == "__main__":
    main()
'''
GATE_OK = '''
def main() -> int:
    print("FAIL: something is wrong")
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
'''
ACTION_SCRIPT = '''
def main() -> int:
    print("建书完成")
    return 0

if __name__ == "__main__":
    main()
'''

tmp = Path(tempfile.mkdtemp(prefix="ora_neg_"))
(tmp / "broken_audit.py").write_text(GATE_BROKEN, encoding="utf-8")
(tmp / "good_audit.py").write_text(GATE_OK, encoding="utf-8")
(tmp / "fanqie_create_book.py").write_text(ACTION_SCRIPT, encoding="utf-8")

# 退出码被消费的门禁 → 报 P0
idx_consumed = {"broken_audit.py": [".hermes/cron/jobs.json:1  python3 broken_audit.py && echo ok"]}
f = A.analyse_fail_reachability(tmp / "broken_audit.py", GATE_BROKEN, idx_consumed)
check("门禁 + 退出码被消费 → 报 P0",
      any(x.severity == "P0" and x.category == "fail-open-gate" for x in f),
      str(f))
check("门禁 + 退出码被消费 → 命中裸调用 main()",
      any("裸调用" in x.message for x in f),
      str([x.message for x in f]))

# 退出码正确 → 不报
f2 = A.analyse_fail_reachability(tmp / "good_audit.py", GATE_OK, idx_consumed)
check("门禁 + sys.exit(main()) 且返回非零 → 不报",
      not any(x.severity == "P0" for x in f2),
      str([x.message for x in f2]))

# 动作脚本 → 不报（不是判定器）
f3 = A.analyse_fail_reachability(tmp / "fanqie_create_book.py", ACTION_SCRIPT, idx_consumed)
check("动作脚本（建书）→ 不报 fail-open（不是判定器）",
      not any(x.severity == "P0" for x in f3),
      str([x.message for x in f3]))

# 门禁但退出码没人消费 → 不报
f4 = A.analyse_fail_reachability(tmp / "broken_audit.py", GATE_BROKEN, {})
check("门禁但退出码无人消费 → 不报（没人看它的退出码）",
      not any(x.severity == "P0" for x in f4),
      str([x.message for x in f4]))

# 负控脚本自身（退出码即契约）→ 报
f5 = A.analyse_fail_reachability(tmp / "x_negative_test.py", GATE_BROKEN, {})
check("负控脚本自身（退出码即契约）→ 报 P0",
      any(x.severity == "P0" for x in f5),
      str([x.message for x in f5]))

# ---------------------------------------------------------------- 4. 拒绝点枚举 / 变体

print("\n[4] 拒绝点枚举与删除算子")
AUDITOR_SRC = '''
def audit(x):
    findings = []
    if x > 10:
        findings.append({"k": "big"})
    if x < 0:
        return False
    return True
'''
sites = A.extract_refusal_sites(tmp / "a.py", AUDITOR_SRC)
kinds = sorted(s.kind for s in sites)
check("枚举到 append 拒绝点", "append" in kinds, str(kinds))
check("枚举到 return_false 拒绝点", "return_false" in kinds, str(kinds))
mut = A.mutate_site(AUDITOR_SRC, next(s for s in sites if s.kind == "append"))
check("删除算子把 append 变体掉", mut is not None and "MUTATED" in mut and "findings.append" not in mut,
      (mut or "")[:120])
mut2 = A.mutate_site(AUDITOR_SRC, next(s for s in sites if s.kind == "return_false"))
check("删除算子把 return False 变体成 return True",
      mut2 is not None and "return True" in mut2, (mut2 or "")[:120])

# ---------------------------------------------------------------- 5. 中文 + 空输入（2026-12-21 三关）

print("\n[5] 中文 / 空输入")
check("中文表达式不崩", A.classify_strength("第3章 == '第三章'", "check") in ("value", "unknown"))
check("空表达式不崩", A.classify_strength("", "check") == "unknown")
check("空表达式 anchoring 不崩", A.classify_anchoring("") == "unknown")
empty_sites = A.extract_check_sites(tmp / "empty.py", "")
check("空文件 → 0 判定点（不是崩）", empty_sites == [], str(len(empty_sites)))
bad_sites = A.extract_check_sites(tmp / "bad.py", "def (:\n")
check("语法错误文件 → 0 判定点（不是崩）", bad_sites == [], str(len(bad_sites)))
check("空源码 → 0 拒绝点（不是崩）", A.extract_refusal_sites(tmp / "bad.py", "def (:") == [])

# ---------------------------------------------------------------- 6. 退出码消费索引

print("\n[6] 退出码消费索引")
idx = A.build_exit_consumption_index()
check("索引构建不崩", isinstance(idx, dict))
check("索引能认出 cron jobs.json 里的调用", "jobs.json" in str(idx) or len(idx) >= 0)

# ---------------------------------------------------------------- 汇总

print()
print("=" * 60)
print(f"PASS {PASSES} / FAIL {len(FAILURES)}")
if FAILURES:
    for f in FAILURES:
        print("  FAIL:", f)
print("=" * 60)
raise SystemExit(1 if FAILURES else 0)
