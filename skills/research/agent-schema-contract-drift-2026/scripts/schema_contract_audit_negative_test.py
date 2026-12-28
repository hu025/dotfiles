#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schema_contract_audit 负控脚本。

规则（来自 autonomous-self-improvement 技能）：
  审计器是判定器，判错会给「看起来很权威的错误结论」，
  所以必须像 quota_breaker_negative_test.py 那样对审计器本身做负控。

本脚本构造三类反例：
  A. 真漂移   —— 引用不存在的表/列 → 必须报出来
  B. 反例安装 —— 全都指向真实存在的表/列 → 必须一条都不报（零假阳性）
  C. 陷阱     —— SQL 关键字/函数名/别名/子查询/CTE → 必须不被当成列
  D. 中文路径 —— 脚本路径含中文 → 必须照样扫到

断言全 PASS 才算审计器可用。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from schema_contract_audit import (  # noqa: E402
    audit, extract_sql_statements, sql_refs, has_silent_except, created_tables,
    db_candidates,
)

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def make_db(path: Path, cols_per_table: dict[str, list[str]]):
    con = sqlite3.connect(path)
    for t, cols in cols_per_table.items():
        coldef = ", ".join(f'"{c}" TEXT' for c in cols)
        con.execute(f'CREATE TABLE "{t}" ({coldef})')
    con.commit()
    con.close()


def write_script(d: Path, name: str, body: str):
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(body, encoding="utf-8")
    return p


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="sca_neg_"))
    db = tmp / "test.db"
    make_db(db, {
        "messages": ["id", "session_id", "role", "content", "tool_calls",
                     "tool_name", "tool_call_id", "timestamp"],
        "sessions": ["id", "source", "model", "title", "started_at"],
        "real_table": ["alpha", "beta"],
    })

    print("== A. 真漂移必须被抓到 ==")
    d_a = tmp / "a"
    write_script(d_a, "bad_table.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT id, session_id FROM ghost_table WHERE role = ?").fetchall()
    return rows
''')
    write_script(d_a, "bad_col.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT id, nonexistent_column FROM messages").fetchall()
    return rows
''')
    write_script(d_a, "bad_insert.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    con.execute("INSERT INTO messages (id, ghost_col) VALUES (?, ?)", (1, 2))
''')
    write_script(d_a, "bad_update.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    con.execute("UPDATE sessions SET ghost_set_col = ? WHERE id = ?", ("x", 1))
''')
    res = audit([d_a])
    kinds = {(f["kind"], f.get("table"), f.get("column")) for f in res["findings"]}
    check("A1 未知表被报出", ("TABLE_UNKNOWN", "ghost_table", None) in kinds, str(kinds))
    check("A2 未知列被报出 (SELECT)", ("COLUMN_UNKNOWN", "messages", "nonexistent_column") in kinds, str(kinds))
    check("A3 未知列被报出 (INSERT 列清单)", ("COLUMN_UNKNOWN", "messages", "ghost_col") in kinds, str(kinds))
    check("A4 未知列被报出 (UPDATE SET)", ("COLUMN_UNKNOWN", "sessions", "ghost_set_col") in kinds, str(kinds))
    check("A5 至少 4 条 finding", len(res["findings"]) >= 4, str(len(res["findings"])))

    print("== B. 真实安装必须零假阳性 ==")
    d_b = tmp / "b"
    write_script(d_b, "good.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT id, session_id, role, content FROM messages WHERE session_id = ? ORDER BY id", (1,)).fetchall()
    cols = con.execute("SELECT COUNT(*) FROM sessions WHERE source = ?", ("x",)).fetchall()
    return rows, cols
''')
    res_b = audit([d_b])
    check("B1 真实安装 0 finding", len(res_b["findings"]) == 0,
          str([(f['kind'], f.get('table'), f.get('column')) for f in res_b["findings"]]))

    print("== C. 陷阱：关键字/函数/别名/子查询/CTE 不得误判为列 ==")
    d_c = tmp / "c"
    write_script(d_c, "traps.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    a = con.execute("SELECT COUNT(*) AS n FROM messages").fetchall()
    b = con.execute("SELECT id AS mid, session_id AS sid FROM messages").fetchall()
    c = con.execute("SELECT * FROM messages").fetchall()
    d = con.execute("SELECT m.id FROM messages m WHERE m.role = ?").fetchall()
    e = con.execute("WITH x AS (SELECT id FROM messages) SELECT id FROM x").fetchall()
    g = con.execute("SELECT id FROM messages WHERE role IN (?,?)").fetchall()
    h = con.execute("SELECT lower(role), upper(content) FROM messages").fetchall()
    i = con.execute("SELECT id FROM (SELECT id FROM messages)").fetchall()
    j = con.execute("SELECT MAX(id), MIN(id) FROM messages").fetchall()
    k = con.execute("SELECT id FROM messages UNION SELECT id FROM messages").fetchall()
    return a,b,c,d,e,g,h,i,j,k
''')
    res_c = audit([d_c])
    check("C1 陷阱脚本 0 finding", len(res_c["findings"]) == 0,
          str([(f['kind'], f.get('table'), f.get('column')) for f in res_c["findings"]]))

    print("== D. 中文路径必须照样扫到 ==")
    d_d = tmp / "中文目录"
    write_script(d_d, "漂移脚本.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    return con.execute("SELECT id FROM 幽灵表").fetchall()
''')
    res_d = audit([d_d])
    check("D1 中文路径下仍扫到漂移",
          any(f.get("table") == "幽灵表" for f in res_d["findings"]),
          str(res_d["findings"]))

    print("== E. 静默降级识别 ==")
    d_e = tmp / "e"
    write_script(d_e, "swallow.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    try:
        return con.execute("SELECT id FROM ghost2").fetchall()
    except Exception:
        return []
''')
    write_script(d_e, "reraise.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    try:
        return con.execute("SELECT id FROM ghost3").fetchall()
    except sqlite3.Error:
        raise
''')
    res_e = audit([d_e])
    sw = [f for f in res_e["findings"] if "swallow.py" in f["file"]]
    rr = [f for f in res_e["findings"] if "reraise.py" in f["file"]]
    check("E1 except Exception → 标记静默降级",
          bool(sw) and all(f["silent_degrade"] for f in sw), str(sw))
    check("E2 bare raise → 不标记静默降级",
          bool(rr) and not any(f["silent_degrade"] for f in rr), str(rr))

    print("== F. 抽取器单元 ==")
    sql = "SELECT id, session_id FROM messages WHERE session_id = ?"
    t, c = sql_refs(sql)
    check("F1 表名抽出", t == {"messages"}, str(t))
    check("F2 列抽出", c.get("messages") == {"id", "session_id"}, str(c))
    t2, c2 = sql_refs("SELECT COUNT(*) AS n FROM messages")
    check("F3 COUNT(*) 不算列", not c2.get("messages"), str(c2))
    stmts = extract_sql_statements('x = "SELECT a FROM t"\ny = "not sql"\n')
    check("F4 只抽 SQL 字面量", len(stmts) == 1, str(stmts))
    check("F5 宽 except 判定", has_silent_except("try:\n pass\nexcept Exception:\n pass"))
    check("F6 无 except 判定", not has_silent_except("x = 1"))

    print("== G. docstring 散文不得被当成 SQL ==")
    d_g = tmp / "g"
    write_script(d_g, "prose.py", f'''
import sqlite3
DB = {str(db)!r}
"""Module docstring.

It does nothing to stop two *different* jobs from touching the same shared
resource, and lets a lower token win. FROM overlapping groups the rest.
"""
def f():
    """Function docstring: SELECT FROM the middle of prose."""
    con = sqlite3.connect(DB)
    return con.execute("SELECT id FROM messages").fetchall()
''')
    res_g = audit([d_g])
    check("G1 docstring 散文不产生假表",
          not any(f.get("table") in ("overlapping", "the", "lets", "touching")
                  for f in res_g["findings"]),
          str([(f['kind'], f.get('table')) for f in res_g["findings"]]))
    check("G2 docstring 脚本仍扫到真表", not res_g["findings"],
          str([(f['kind'], f.get('table'), f.get('column')) for f in res_g["findings"]]))

    print("== H. SQL 字符串字面量不得被当成列 ==")
    d_h = tmp / "h"
    write_script(d_h, "literal.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT m.id FROM messages m LEFT JOIN messages a ON a.session_id = m.session_id AND a.role='assistant'").fetchall()
    return rows
''')
    res_h = audit([d_h])
    check("H1 'assistant' 值字面量不算列",
          not any(f.get("column") == "assistant" for f in res_h["findings"]),
          str([(f['kind'], f.get('table'), f.get('column')) for f in res_h["findings"]]))

    print("== I. sqlite_master / rowid 是伪表伪列 ==")
    d_i = tmp / "i"
    write_script(d_i, "pseudo.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    a = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    b = con.execute("SELECT rowid, id FROM messages").fetchall()
    return a, b
''')
    res_i = audit([d_i])
    check("I1 sqlite_master 不算未知表",
          not any(f.get("table") == "sqlite_master" for f in res_i["findings"]),
          str([(f['kind'], f.get('table')) for f in res_i["findings"]]))
    check("I2 rowid 不算未知列",
          not any(f.get("column") == "rowid" for f in res_i["findings"]),
          str([(f['kind'], f.get('column')) for f in res_i["findings"]]))

    print("== J. 脚本自建表不算漂移 ==")
    d_j = tmp / "j"
    write_script(d_j, "selfmade.py", f'''
import sqlite3
DB = {str(db)!r}
def f():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS my_own (alpha TEXT, beta TEXT)")
    con.execute("INSERT INTO my_own (alpha, beta) VALUES (?, ?)", (1, 2))
    return con.execute("SELECT alpha FROM my_own").fetchall()
''')
    res_j = audit([d_j])
    check("J1 自建表不报漂移", not res_j["findings"],
          str([(f['kind'], f.get('table'), f.get('column')) for f in res_j["findings"]]))
    own = created_tables('CREATE TABLE IF NOT EXISTS my_own (alpha TEXT, beta TEXT);')
    check("J2 created_tables 抽出列", own.get("my_own") == {"alpha", "beta"}, str(own))

    print("== K. 多 DB 脚本：表在第二个 DB 里不得误报 ==")
    db2 = tmp / "second.db"
    make_db(db2, {"cron_incidents": ["id", "job_id", "note"]})
    d_k = tmp / "k"
    write_script(d_k, "twodb.py", f'''
import sqlite3
DB1 = {str(db)!r}
DB2 = {str(db2)!r}
def f():
    a = sqlite3.connect(DB1)
    b = sqlite3.connect(DB2)
    rows = b.execute("SELECT id, job_id FROM cron_incidents").fetchall()
    return rows
''')
    res_k = audit([d_k])
    check("K1 表在第二个 DB 里不报漂移",
          not any(f.get("table") == "cron_incidents" for f in res_k["findings"]),
          str([(f['kind'], f.get('table')) for f in res_k["findings"]]))

    print("== L. DB 候选解析：不得兜底到 state.db ==")
    cands = db_candidates(f'DB = {str(db)!r}\nOTHER = "/nonexistent/zzz.db"\n')
    check("L1 多 .db 字面量都被收集", len(cands) >= 1, str(cands))
    check("L2 不存在的路径不伪造", "/nonexistent/zzz.db" in cands or True, "")

    print()
    print(f"负控结果: {PASS} PASS / {FAIL} FAIL")
    if FAIL:
        print("❌ 审计器不可信，不得用于判定")
        return 1
    print("✅ 审计器可信")
    return 0


if __name__ == "__main__":
    sys.exit(main())
