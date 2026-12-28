#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schema_contract_audit.py — 技能脚本「契约漂移」审计器

来源：arXiv:2605.10990《Skill Drift Is Contract Violation》(SkillGuard/SkillDrift)
      + MCP schema drift 实战（工具描述不变、参数指纹变，agent 无感）

原理：
  本机 50+ auditor 脚本把 DB 的表名/列名硬编码在 SQL 字符串里。
  Hermes 从 v0.22 升到 v1.1.0，state.db 的 schema_version 已到 35，
  `messages` 表被 ALTER 追加了 20+ 列。脚本不会报错——它们会
  **静默地** 返回「没有发现」，因为 except 吞掉了 OperationalError。

  这就是「契约漂移」在本机的真实形态：
  不是崩溃，是**判定器悄悄失效，给出看起来权威的错误结论**。

三层检查：
  1. TABLE_UNKNOWN   —— SQL 引用的表在任何候选 DB 里都不存在
  2. COLUMN_UNKNOWN  —— SQL 引用的列在目标表里不存在
  3. SILENT_DEGRADE  —— 脚本存在宽 except，schema 漂移会被吞成「无发现」

用法：
  python3 schema_contract_audit.py [--root DIR]... [--json]

负控：
  python3 schema_contract_audit_negative_test.py
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

# ---------------------------------------------------------------- 正则

SQL_RE = re.compile(
    r"\b(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO|CREATE\s+TABLE)\b",
    re.I)
# 标识符：Unicode 感知（Python 标识符允许中文），首字符必须是字母/下划线
IDENT = r"[^\W\d]\w*"
TABLE_REF_RE = re.compile(
    rf"\b(?:FROM|JOIN|INTO|UPDATE)\s+[\"'`\[]?({IDENT})", re.I | re.UNICODE)
INSERT_COLS_RE = re.compile(
    rf"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE)\s+[\"'`\[]?({IDENT})"
    r"[\"'`\]]?\s*\(([^)]*)\)", re.I | re.UNICODE)
UPDATE_SET_RE = re.compile(
    rf"\bUPDATE\s+[\"'`\[]?({IDENT})[\"'`\]]?\s+SET\s+(.+?)(?:\bWHERE\b|$)",
    re.I | re.S | re.UNICODE)
SELECT_PROJ_RE = re.compile(
    r"\bSELECT\s+(?:DISTINCT\s+)?(.+?)\s+FROM\s+", re.I | re.S)
CTE_RE = re.compile(
    rf"\bWITH\s+(?:RECURSIVE\s+)?({IDENT}(?:\s*,\s*{IDENT})*)\s+AS\s*\(", re.I | re.UNICODE)
IDENT_RE = re.compile(rf"{IDENT}\Z", re.UNICODE)
# CREATE TABLE [IF NOT EXISTS] name ( coldef, ... )
CREATE_TABLE_RE = re.compile(
    rf"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"'`\[]?({IDENT})"
    r"[\"'`\]]?\s*\((.*?)\)\s*;?", re.I | re.S | re.UNICODE)
# 单引号字符串字面量（SQL 值）——必须剔除，否则 'assistant' 会被当成列
STR_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")

# 伪表 / 伪列：SQLite 内建，任何 DB 都有
PSEUDO_TABLES = {"sqlite_master", "sqlite_temp_master", "sqlite_sequence"}
PSEUDO_COLUMNS = {"rowid", "oid", "_rowid_"}

SQL_KEYWORDS = {
    "select", "from", "where", "and", "or", "not", "null", "is", "in", "like",
    "between", "exists", "case", "when", "then", "else", "end", "distinct",
    "group", "by", "order", "limit", "offset", "having", "as", "on", "join",
    "inner", "left", "right", "outer", "cross", "union", "all", "asc", "desc",
    "insert", "into", "values", "update", "set", "delete", "create", "table",
    "if", "replace", "conflict", "abort", "primary", "key", "default", "unique",
    "count", "sum", "avg", "min", "max", "coalesce", "substr", "length",
    "lower", "upper", "trim", "cast", "round", "abs", "json_extract",
    "typeof", "iif", "printf", "group_concat", "row_number", "over", "partition",
    "strftime", "datetime", "julianday", "date", "time", "now", "random",
    "pragma", "table_info", "with", "recursive", "returning", "do", "nothing",
    "true", "false", "current_timestamp", "nulls", "first", "last",
    "constraint", "foreign", "check", "references", "cascade", "restrict",
    "autoincrement", "integer", "text", "real", "blob", "numeric", "boolean",
    "without", "rowid", "using", "natural", "temp", "temporary", "exists",
}


# ---------------------------------------------------------------- 工具函数

def _norm_ident(tok: str) -> str:
    tok = tok.strip().strip('"\'`[]')
    return tok.split(".")[-1] if tok else tok


def _is_ident(tok: str) -> bool:
    return bool(tok) and bool(IDENT_RE.match(tok))


def _strip_literals(sql: str) -> str:
    """把单引号字符串字面量替换成空串，避免 'assistant' 被当成列名。"""
    return STR_LITERAL_RE.sub("''", sql)


def _cte_names(sql: str) -> set[str]:
    out: set[str] = set()
    m = CTE_RE.search(sql)
    if m:
        for part in m.group(1).split(","):
            n = _norm_ident(part)
            if n:
                out.add(n.lower())
    return out


def _strip_alias(col: str) -> str | None:
    col = col.strip()
    if not col:
        return None
    if re.search(r"\bas\b", col, re.I):
        col = re.split(r"\bas\b", col, flags=re.I)[0]
    col = col.strip()
    if "*" in col or "(" in col:
        return None
    col = _norm_ident(col)
    if not col or col.lower() in SQL_KEYWORDS:
        return None
    if not _is_ident(col):
        return None
    return col


def extract_sql_statements(source: str) -> list[str]:
    """用 AST 找字符串字面量里的 SQL。

    关键：**排除 docstring**——模块/类/函数的文档字符串是散文，
    里面的 "from overlapping" 会被误当成 SQL。
    """
    out: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    if tree is None:
        for m in re.finditer(r"(['\"])(.{12,}?)\1", source, re.S):
            if SQL_RE.search(m.group(2)):
                out.append(m.group(2))
        return out

    # 收集 docstring 节点 id
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and \
                    isinstance(body[0].value, ast.Constant) and \
                    isinstance(body[0].value.value, str):
                doc_ids.add(id(body[0].value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in doc_ids:
                continue
            s = node.value
            if SQL_RE.search(s) and len(s) > 12:
                out.append(s)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = [v.value for v in node.values
                     if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            joined = "".join(parts)
            if SQL_RE.search(joined) and len(joined) > 12:
                out.append(joined)
    return out


def sql_refs(sql: str) -> tuple[set[str], dict[str, set[str]]]:
    """返回 (表集合, {表: 列集合})。字面量已剔除，CTE 已排除。"""
    sql = _strip_literals(sql)
    tables: set[str] = set()
    cols: dict[str, set[str]] = {}
    ctes = _cte_names(sql)

    for m in TABLE_REF_RE.finditer(sql):
        t = _norm_ident(m.group(1))
        if t and t.lower() not in SQL_KEYWORDS and t.lower() not in ctes \
                and t.lower() not in PSEUDO_TABLES:
            tables.add(t)

    def add(tbl: str, col: str | None):
        if not col:
            return
        cols.setdefault(tbl, set()).add(col)

    for m in INSERT_COLS_RE.finditer(sql):
        t = _norm_ident(m.group(1))
        if t.lower() in ctes:
            continue
        for c in re.split(r",", m.group(2)):
            c = _norm_ident(c)
            if c and c.lower() not in SQL_KEYWORDS and _is_ident(c):
                add(t, c)
                tables.add(t)

    for m in UPDATE_SET_RE.finditer(sql):
        t = _norm_ident(m.group(1))
        if t.lower() in ctes:
            continue
        tables.add(t)
        for assign in re.split(r",(?![^()]*\))", m.group(2)):
            lhs = assign.split("=")[0]
            c = _norm_ident(lhs)
            if c and c.lower() not in SQL_KEYWORDS and _is_ident(c):
                add(t, c)

    for m in SELECT_PROJ_RE.finditer(sql):
        proj = m.group(1)
        tail = sql[m.end():]
        tm = re.match(rf"\s*({IDENT})", tail, re.UNICODE)
        if not tm:
            continue
        t = _norm_ident(tm.group(1))
        if t.lower() in SQL_KEYWORDS or t.lower() in ctes:
            continue
        for raw in proj.split(","):
            c = _strip_alias(raw)
            if c:
                add(t, c)

    for m in re.finditer(
            rf"\bJOIN\s+({IDENT})\s+(?:AS\s+)?({IDENT})?\s+ON\s+(.+?)"
            r"(?:\bWHERE\b|\bJOIN\b|\bLEFT\b|\bGROUP\b|$)",
            sql, re.I | re.S | re.UNICODE):
        t = _norm_ident(m.group(1))
        if t.lower() in ctes:
            continue
        tables.add(t)
        for side in m.group(3).split("=")[1:]:
            c = _strip_alias(side)
            if c:
                add(t, c)
    return tables, cols


def created_tables(source: str) -> dict[str, set[str]]:
    """脚本自己 CREATE 的表 → {表: 列集合}。自建表不算契约漂移。

    关键：CREATE 语句通常在字符串字面量里（execute("CREATE TABLE ..."))，
    且**常常没有结尾分号**，所以必须从「抽出的 SQL 语句」里找，
    不能直接正则扫源码（2026-12-28 实测踩到：raw 扫源码 → created={} → 误报）。

    本函数既接受 **Python 源码**，也接受 **裸 SQL 串**
    （裸串会直接走正则分支，不经 AST）。
    """
    out: dict[str, set[str]] = {}

    def harvest(sql: str):
        for m in CREATE_TABLE_RE.finditer(sql):
            t = _norm_ident(m.group(1))
            cols: set[str] = set()
            for part in re.split(r",(?![^()]*\))", m.group(2)):
                tok = part.strip().split()
                if not tok:
                    continue
                first = _norm_ident(tok[0])
                if first.lower() in SQL_KEYWORDS or not _is_ident(first):
                    continue
                cols.add(first)
            out[t] = cols

    # 裸 SQL：直接正则
    if SQL_RE.search(source) and not _looks_like_python(source):
        harvest(source)
        return out
    for sql in extract_sql_statements(source):
        harvest(sql)
    return out


def _looks_like_python(src: str) -> bool:
    """粗判：是否像 Python 源码（含 def/class/import/括号调用）。"""
    if re.search(r"^\s*(def|class|import|from)\s", src, re.M):
        return True
    if re.search(r"\w+\s*\(", src) and "=" in src:
        return True
    return False


# ---------------------------------------------------------------- DB 解析

DB_LITERAL_RE = re.compile(r"[\"']([^\"']*?\.db)[\"']")


def db_candidates(source: str) -> list[str]:
    """脚本引用到的所有 .db 路径字面量（去重、保序）。"""
    out: list[str] = []
    for m in DB_LITERAL_RE.finditer(source):
        p = m.group(1)
        if p not in out:
            out.append(p)
    return out


def resolve_db_path(raw: str) -> Path | None:
    """把 .db 字面量解析成真实存在的路径。

    注意：**不做 state.db 兜底**——脚本点名了别的 DB，兜底到 state.db
    会制造「表在 state.db 不存在」的假阳性（2026-12-28 实测踩到）。
    """
    if not raw:
        return None
    p = Path(os.path.expanduser(raw))
    if p.is_absolute():
        return p if p.exists() else None
    home = Path.home()
    for cand in (home / ".hermes" / raw, home / ".hermes" / "state" / raw,
                 home / ".hermes" / "cron" / raw, home / raw):
        if cand.exists():
            return cand
    return None


def live_schema(db: Path) -> dict[str, set[str]]:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except Exception:
        return {}
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        out = {}
        for t in names:
            try:
                out[t] = {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}
            except Exception:
                out[t] = set()
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- 扫描

SKILL_ROOTS = [
    Path.home() / ".hermes" / "skills" / "research",
    Path.home() / ".hermes" / "skills" / "autonomous-ai-agents",
    Path.home() / "dotfiles" / "skills" / "research",
]
# 审计器自身（及其负控）不参与扫描——负控里故意造了 ghost 表
SELF_SKIP = {"agent-schema-contract-drift-2026"}


def iter_scripts(roots: list[Path]):
    seen = set()
    for root in roots:
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.py")):
            try:
                rp = p.resolve()
            except Exception:
                continue
            if rp in seen:
                continue
            seen.add(rp)
            if any(s in str(rp) for s in SELF_SKIP):
                continue
            yield p


def has_silent_except(src: str) -> bool:
    """存在宽 except（非 re-raise）→ schema 错误会被吞成「无发现」。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            body = node.body
            if len(body) == 1 and isinstance(body[0], ast.Raise):
                continue
            names: list[str] = []
            if node.type:
                try:
                    names = ([ast.unparse(n) for n in node.type.elts]
                             if isinstance(node.type, ast.Tuple)
                             else [ast.unparse(node.type)])
                except Exception:
                    names = []
            if not names or any(
                    n in ("Exception", "BaseException", "sqlite3.Error",
                          "sqlite3.DatabaseError", "sqlite3.OperationalError")
                    or n.endswith("Error") for n in names):
                return True
    return False


def audit(roots: list[Path]) -> dict:
    schema_cache: dict[str, dict[str, set[str]]] = {}
    findings = []
    scanned = 0
    dbs_seen: set[str] = set()

    for path in iter_scripts(roots):
        try:
            src = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        stmts = extract_sql_statements(src)
        if not stmts:
            continue
        scanned += 1

        # 候选 DB：该脚本引用到的所有 .db
        schemas: list[tuple[str, dict[str, set[str]]]] = []
        for raw in db_candidates(src):
            dbp = resolve_db_path(raw)
            if dbp is None:
                continue
            key = str(dbp)
            dbs_seen.add(key)
            if key not in schema_cache:
                schema_cache[key] = live_schema(dbp)
            if schema_cache[key]:
                schemas.append((key, schema_cache[key]))
        if not schemas:
            continue

        silent = has_silent_except(src)
        owned = created_tables(src)

        tables_seen: set[str] = set()
        cols_seen: dict[str, set[str]] = {}
        for sql in stmts:
            t, c = sql_refs(sql)
            tables_seen |= t
            for tbl, cc in c.items():
                cols_seen.setdefault(tbl, set()).update(cc)

        for tbl in sorted(tables_seen):
            if any(tbl in sch for _, sch in schemas):
                continue
            if tbl in owned:
                continue  # 脚本自建表
            findings.append({
                "kind": "TABLE_UNKNOWN", "file": str(path),
                "table": tbl,
                "detail": f"表 {tbl} 在脚本引用的任何 DB 中都不存在",
                "silent_degrade": silent,
            })

        for tbl, cc in sorted(cols_seen.items()):
            holders = [(k, sch[tbl]) for k, sch in schemas if tbl in sch]
            if tbl in owned and not holders:
                own_cols = owned[tbl]
                for col in sorted(cc):
                    if col.lower() in PSEUDO_COLUMNS:
                        continue
                    if col not in own_cols:
                        findings.append({
                            "kind": "COLUMN_UNKNOWN", "file": str(path),
                            "table": tbl, "column": col,
                            "detail": f"{tbl}.{col} 不在脚本自建的表定义里",
                            "silent_degrade": silent,
                        })
                continue
            if not holders:
                continue
            for col in sorted(cc):
                if col.lower() in PSEUDO_COLUMNS:
                    continue
                # 列存在于任何一个持有该表的 DB 即通过（避免跨库误报）
                if any(col in hcols for _, hcols in holders):
                    continue
                dbs = ", ".join(os.path.basename(k) for k, _ in holders)
                findings.append({
                    "kind": "COLUMN_UNKNOWN", "file": str(path),
                    "table": tbl, "column": col,
                    "detail": f"{tbl}.{col} 不存在（{dbs} 中该表现有 "
                              f"{len(holders[0][1])} 列）",
                    "silent_degrade": silent,
                })

    return {
        "scripts_scanned": scanned,
        "dbs": sorted(dbs_seen),
        "findings": findings,
        "table_unknown": sum(1 for f in findings if f["kind"] == "TABLE_UNKNOWN"),
        "column_unknown": sum(1 for f in findings if f["kind"] == "COLUMN_UNKNOWN"),
        "silent_degrade_files": len({f["file"] for f in findings if f["silent_degrade"]}),
        "affected_files": len({f["file"] for f in findings}),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", action="append", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    roots = [Path(r) for r in args.root] if args.root else SKILL_ROOTS
    res = audit(roots)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print("=" * 72)
    print("技能脚本「契约漂移」审计 — schema_contract_audit")
    print("=" * 72)
    print(f"扫描脚本      : {res['scripts_scanned']}")
    print(f"涉及 DB       : {', '.join(os.path.basename(d) for d in res['dbs']) or '(无)'}")
    print(f"受影响文件    : {res['affected_files']}")
    print(f"未知表        : {res['table_unknown']}")
    print(f"未知列        : {res['column_unknown']}")
    print(f"静默降级文件  : {res['silent_degrade_files']}")
    print()
    if not res["findings"]:
        print("✅ 未发现契约漂移")
        return 0
    by_file: dict[str, list] = {}
    for f in res["findings"]:
        by_file.setdefault(f["file"], []).append(f)
    for fp in sorted(by_file):
        print(f"── {fp}")
        for f in by_file[fp]:
            flag = " [静默降级]" if f["silent_degrade"] else ""
            print(f"   {f['kind']:<15} {f['detail']}{flag}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
