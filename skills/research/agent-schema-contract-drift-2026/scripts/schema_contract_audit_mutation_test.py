#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schema_contract_audit 变异测试（mutation test）。

为什么需要它：
  负控用的是**构造的**假脚本。真实安装里跑出「0 漂移」时，
  有两种可能：
    (a) 真的没漂移
    (b) 审计器根本没读到那些脚本（路径没覆盖 / SQL 没抽出来 / DB 没解析对）
  **两者输出的数字一模一样**（都是 0 finding）。

  所以「0 finding」本身不可信，必须用变异测试证伪：
  把真实安装里的一个列名改坏 → 审计器必须报出；
  改回来 → 必须不再报。这才证明审计链路是通的。

用法：
  python3 schema_contract_audit_mutation_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from schema_contract_audit import audit  # noqa: E402

PASS, FAIL = 0, 0

# 变异测试目标：必须含**内联 SQL 字面量**（能安全改列名的脚本）
# 注意：有些 auditor 把 SQL 拼在 helper 里（plan_adherence_audit.py），
# 那种脚本抽不出 SQL，不能当变异目标 —— 否则测试会假失败。
TARGET_CANDIDATES = [
    Path.home() / ".hermes" / "skills" / "research" / "agent-observation-fidelity-2026"
    / "scripts" / "obs_fidelity_audit.py",
    Path.home() / ".hermes" / "skills" / "research" / "agent-failure-attribution-2026"
    / "scripts" / "etd_analyzer.py",
    Path.home() / ".hermes" / "skills" / "research" / "agent-tool-choice-ambiguity-2026"
    / "scripts" / "tool_choice_audit.py",
]


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def pick_target():
    """选一个既存在、又含内联 SQL 字面量、且能安全改列名的脚本。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from schema_contract_audit import extract_sql_statements
    for p in TARGET_CANDIDATES:
        if not p.exists():
            continue
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        stmts = extract_sql_statements(src)
        if not stmts:
            continue
        joined = "\n".join(stmts)
        if "FROM messages" in joined:
            return p
    return None


def main() -> int:
    target = pick_target()
    if target is None:
        print("❌ 找不到变异测试目标脚本")
        return 1
    print(f"变异目标: {target}\n")

    src = target.read_text(encoding="utf-8", errors="replace")

    print("== M1. 基线：真实脚本原样跑，审计器必须能读懂它 ==")
    tmp = Path(tempfile.mkdtemp(prefix="sca_mut_"))
    base_dir = tmp / "base"
    base_dir.mkdir()
    work = base_dir / target.name
    work.write_text(src, encoding="utf-8")
    base = audit([base_dir])
    check("M1.1 审计器扫到了脚本", base["scripts_scanned"] >= 1,
          f"scanned={base['scripts_scanned']}")
    check("M1.2 识别出了 DB", len(base["dbs"]) >= 1, f"dbs={base['dbs']}")
    base_finding_keys = {(f["kind"], f.get("table"), f.get("column"))
                         for f in base["findings"]}
    print(f"       基线 finding 数: {len(base['findings'])}")

    print("== M2. 变异：把一个真实列名改坏 → 审计器必须报出 ==")
    # 从**实际抽出的 SQL** 里找一个能安全替换的列标记，
    # 不猜脚本源码长什么样（2026-12-28 实测：猜的标记不存在的教训）。
    import sqlite3
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from schema_contract_audit import extract_sql_statements, sql_refs
    state = Path.home() / ".hermes" / "state.db"
    con = sqlite3.connect(f"file:{state}?mode=ro", uri=True)
    msgs_cols = {r[1] for r in con.execute('PRAGMA table_info("messages")')}
    con.close()

    stmts = extract_sql_statements(src)
    marker = None
    mutated_col = None
    for s in stmts:
        t, c = sql_refs(s)
        for tbl, cols in c.items():
            if tbl != "messages":
                continue
            for col in cols:
                if col not in msgs_cols:
                    continue
                # 优先带表前缀的标记（m.role / messages.role），改起来最安全
                for cand in (f"m.{col}", f"messages.{col}", f'"{col}"', col):
                    if cand in s:
                        marker, mutated_col = cand, col
                        break
                if marker:
                    break
            if marker:
                break
        if marker:
            break
    if marker is None:
        print("❌ 抽出的 SQL 里找不到可安全变异的列标记")
        print("   stmts:", stmts[:3])
        return 1

    bad_col = mutated_col + "__MUTATED"
    if marker.startswith("m.") or marker.startswith("messages."):
        replacement = marker.replace(mutated_col, bad_col)
    elif marker.startswith('"'):
        replacement = f'"{bad_col}"'
    else:
        replacement = bad_col
    mut_src = src.replace(marker, replacement)
    check("M2.0 变异标记确实存在于源码", mut_src != src, f"marker={marker!r}")
    mut_dir = tmp / "mut"
    mut_dir.mkdir()
    work2 = mut_dir / target.name
    work2.write_text(mut_src, encoding="utf-8")
    mut = audit([mut_dir])
    mut_keys = {(f["kind"], f.get("table"), f.get("column")) for f in mut["findings"]}
    check("M2.1 变异后报出了新 finding",
          len(mut["findings"]) > len(base["findings"]),
          f"base={len(base['findings'])} mut={len(mut['findings'])}")
    check("M2.2 变异列被点名",
          any(k[2] == bad_col for k in mut_keys),
          f"mut_keys={sorted(mut_keys)[:8]}")

    print("== M3. 还原：把列名改回去 → 变异 finding 必须消失 ==")
    restore_dir = tmp / "restore"
    restore_dir.mkdir()
    work3 = restore_dir / target.name
    work3.write_text(src, encoding="utf-8")
    restored = audit([restore_dir])
    check("M3.1 还原后 finding 数回到基线",
          len(restored["findings"]) == len(base["findings"]),
          f"base={len(base['findings'])} restored={len(restored['findings'])}")
    check("M3.2 变异列不再出现",
          not any(k[2] == bad_col for k in
                  {(f["kind"], f.get("table"), f.get("column"))
                   for f in restored["findings"]}),
          "")

    print("== M4. 换表名变异 → 必须报 TABLE_UNKNOWN ==")
    bad_tbl = "mutated_ghost_table"
    tbl_src = src.replace("FROM messages", f"FROM {bad_tbl}", 1)
    if tbl_src != src:
        tbl_dir = tmp / "tblmut"
        tbl_dir.mkdir()
        work4 = tbl_dir / target.name
        work4.write_text(tbl_src, encoding="utf-8")
        tmut = audit([tbl_dir])
        check("M4.1 换表名被点名",
              any(f.get("table") == bad_tbl for f in tmut["findings"]),
              str([(f['kind'], f.get('table')) for f in tmut['findings']][:8]))
    else:
        check("M4.1 换表名被点名", True, "(脚本无 'FROM messages' 文本，跳过)")

    print()
    print(f"变异测试结果: {PASS} PASS / {FAIL} FAIL")
    shutil.rmtree(tmp, ignore_errors=True)
    if FAIL:
        print("❌ 审计链路未打通 —— 「0 漂移」不可信")
        return 1
    print("✅ 审计链路已打通 —— 「0 漂移」是真实结论")
    return 0


if __name__ == "__main__":
    sys.exit(main())
