#!/usr/bin/env python3
"""提交门禁精度审计（commit-guard precision）——把 Hermes 的写入门禁映射到
arXiv:2609.29522 的守卫分类上，并用本地实测量化「过度拦截 vs 漏放」。

论文核心主张（arXiv:2609.29522，已核实真实存在）：
  - 把「状态变了」分成三类：**invalidating race**（破坏声明的安全谓词）、
    **predicate-preserving race**（变了但谓词仍成立）、**irrelevant race**（无关变化）。
  - 三种守卫：
      G_e  global-epoch guard   —— 只要有任何状态变化就拦
      G_v  read-set version guard —— 只在「读过的那个资源版本前进」时拦
      G_p  commit predicate guard —— 重新求值安全谓词 P(u,s) 本身
  - 实测（PostgreSQL 基准的 benign race 上）：
      runtime-held version guard 拦 **80%**，global-epoch guard 拦 **100%**，
      row-local predicate guard 拦 **0%**。
  - 结论：**陈旧 ≠ 不安全**。版本/epoch 守卫 = 大量过度拦截（假拒绝）；
    谓词守卫才既不漏放又不误伤。

本脚本做两件事：
  1) **静态分类**（AST 解析，不靠字符串）：Hermes 实现的到底是 G_e / G_v / G_p。
  2) **动态实测**：构造 benign / irrelevant / invalidating 三类 race，
     跑真安装的 FileLedger.decide()，量出「拦了但不该拦」（假拒绝）。

★ 验收铁律：本脚本自己必须有负控（见 commit_guard_precision_negative_test.py）：
  只跑真实安装永远发现不了审计器自己的 bug。

用法:
  python3 commit_guard_precision_audit.py            # 全量
  python3 commit_guard_precision_audit.py --json     # 机器可读
退出码 0 = 审计跑通（不管 finding 数）。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import sys
from pathlib import Path

HERMES_ROOT = Path(os.environ.get("HERMES_ROOT", "/home/saber/.hermes/hermes-agent"))
sys.path.insert(0, str(HERMES_ROOT))

GUARD_KINDS = {
    "G_e": "global-epoch guard（任何状态变化都拦）",
    "G_v": "read-set version guard（读过的资源版本前进就拦）",
    "G_p": "commit predicate guard（重新求值安全谓词 P(u,s)）",
}

# 论文的基准数字（用于对照）
PAPER_BENIGN_BLOCK_RATE = {"G_e": 1.00, "G_v": 0.80, "G_p": 0.00}


# ── 1. 静态分类（AST，不用字符串匹配）────────────────────────────────────────
def _func_source(tree: ast.AST, name: str) -> ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def classify_guard() -> dict:
    """静态判定：Hermes 的 write_file 门禁属于 G_e / G_v / G_p 哪一类。"""
    out = {"evidence": [], "kind": None, "confidence": None}

    state_py = HERMES_ROOT / "tools/builtin/files/state.py"
    guards_py = HERMES_ROOT / "tools/builtin/files/guards.py"
    if not state_py.exists() or not guards_py.exists():
        out["error"] = f"未找到 Hermes 文件工具源码（HERMES_ROOT={HERMES_ROOT}）"
        return out

    st_src = state_py.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(st_src)

    decide = _func_source(tree, "decide")
    if decide is None:
        out["error"] = "state.py 中未找到 FileLedger.decide()"
        return out

    # 收集 decide() 真正用到的属性/调用名（**只看代码，不看字符串常量**）
    attrs: set[str] = set()
    calls: set[str] = set()
    for node in ast.walk(decide):
        if isinstance(node, ast.Attribute):
            attrs.add(node.attr)
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                calls.add(f.id)
            elif isinstance(f, ast.Attribute):
                calls.add(f.attr)

    # G_v 标志：拿 version 元组直接做相等比较
    version_cmp = bool(
        {n for n in ast.walk(decide) if isinstance(n, ast.Compare)}
        and "version" in attrs
    )
    # 更精确：找 `view.version != current_version` 这类比较
    exact_version_equality = False
    for node in ast.walk(decide):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute):
            if node.left.attr == "version":
                exact_version_equality = True

    # G_p 标志：决定函数里出现**内容级**谓词求值 —— 即调用了
    # version_sha256 / known_sha256 / digest / content 这类**内容摘要**函数。
    content_predicate_calls = sorted(calls & {"version_sha256", "known_sha256", "sha256"})
    # 仅仅在消息字符串里出现 "content" 不算 —— 必须是真的调用
    string_only_content = "content" in attrs

    out["evidence"] = [
        f"decide() AST 节点: {len(list(ast.walk(decide)))}",
        f"版本元组相等比较 (attr 'version' in Compare): {exact_version_equality}",
        f"内容摘要级谓词调用 (version_sha256/known_sha256/sha256): "
        f"{content_predicate_calls or '无'}",
        f"字符串/属性里出现 content（非判据）: {string_only_content}",
    ]

    if content_predicate_calls:
        out["kind"] = "G_p"
        out["confidence"] = "high"
    elif exact_version_equality:
        out["kind"] = "G_v"
        out["confidence"] = "high"
    else:
        out["kind"] = "G_e"
        out["confidence"] = "low"
    out["verdict_zh"] = GUARD_KINDS.get(out["kind"], "未能分类")
    out["paper_benign_block_rate"] = PAPER_BENIGN_BLOCK_RATE.get(out["kind"])
    return out


# ── 2. 动态实测 ──────────────────────────────────────────────────────────────
def _mk_version(content: str, *, mtime_ns: int = 1_700_000_000_000_000_000,
                size: int | None = None) -> "object":
    """造一个与 Hermes 同构的 Version：``dev:ino:size:mtime_ns:ctime_ns:sha256``。"""
    from tools.builtin.files.state import Version

    digest = hashlib.sha256(content.encode("utf-8")).digest()
    n = len(content.encode("utf-8")) if size is None else size
    return Version(f"1:2:{n}:{mtime_ns}:{mtime_ns}:{digest.hex()}")


def _scenario_b1(L):
    """benign：外部无关编辑 → 版本前进但与本次写入无关。"""
    L.saw("t1", "/x/a.txt", _mk_version("original"), complete=True)
    return L.decide("t1", "/x/a.txt", _mk_version("original + unrelated log"), whole_file=True)


def _scenario_i1(L):
    """invalidating：外部把基线内容改了 → 写回旧基线会覆盖外部改动。"""
    L.saw("t1", "/x/a.txt", _mk_version("original"), complete=True)
    return L.decide("t1", "/x/a.txt", _mk_version("REPLACED BY SOMEONE ELSE"), whole_file=True)


def _scenario_b2(L):
    """benign：自己写完后写回同内容 → 版本一致。"""
    L.saw("t1", "/x/a.txt", _mk_version("original"), complete=True)
    L.wrote("t1", "/x/a.txt", _mk_version("original"))
    return L.decide("t1", "/x/a.txt", _mk_version("original"), whole_file=True)


def _scenario_i2(L):
    """invalidating：兄弟 subagent 在本 agent 读之后写了同文件。"""
    L.saw("t1", "/x/a.txt", _mk_version("original"), complete=True)
    L.wrote("t2", "/x/a.txt", _mk_version("sibling content"))
    return L.decide("t1", "/x/a.txt", _mk_version("sibling content"), whole_file=True)


def _scenario_b3(L):
    """irrelevant：内容字节完全相同，只有 mtime 变了（touch）。"""
    L.saw("t1", "/x/a.txt", _mk_version("same bytes", mtime_ns=1), complete=True)
    return L.decide("t1", "/x/a.txt", _mk_version("same bytes", mtime_ns=2), whole_file=True)


def _scenario_b4(L):
    """benign：外部编辑**内容相同但元数据变了**（如 chmod / utime）——
    与 B3 同类但走真实 _file_version 的元数据维度。"""
    L.saw("t1", "/x/a.txt", _mk_version("same bytes", mtime_ns=1), complete=True)
    return L.decide("t1", "/x/a.txt", _mk_version("same bytes", mtime_ns=1, size=999),
                    whole_file=True)


# ★★ 关于 B1 的分类更正（2026-12-31 实测踩坑后修正）：
#   初版把 B1（外部改了内容）标成 benign，理由是「改动与本次写入无关」。
#   **这是错的 —— 错在忽略了「效果作用域」**：
#   本场景是 **write_file 整文件覆盖**（whole-file scope），安全谓词是
#   「我读到的内容仍是当前内容」。任何内容变化都会让「写回我的旧副本」丢失外部改动，
#   因此它对整文件作用域就是 **invalidating**，必须拦。
#   论文里 predicate guard 误拦 0%，前提是 **row-local 作用域**
#   （只写那一行，就只检查那一行的谓词）。作用域一变，benign 的定义就变。
#   → 结论：讨论「陈旧是否安全」**必须先说清效果作用域**，否则 benign/validating
#     的二分是相对作用域而言的，不是绝对的。
SCENARIOS = [
    ("B1_self_write_same_content", "benign",
     "agent 自己刚写过该文件，再写同内容（版本一致）", False, _scenario_b2),
    ("B2_touch_only_irrelevant", "irrelevant",
     "内容字节完全相同，只有 mtime 变了（touch）→ 谓词显然仍成立", False, _scenario_b3),
    ("B3_metadata_only_change", "benign",
     "内容完全相同，只有 size/元数据变了（权限/属性变动）", False, _scenario_b4),
    ("I1_external_content_change", "invalidating",
     "外部改了内容 → 整文件写回会覆盖外部改动（whole-file 作用域下这是 invalidating）",
     True, _scenario_i1),
    ("I2_sibling_wrote_after_read", "invalidating",
     "兄弟 subagent 在本 agent 读之后写了同文件", True, _scenario_i2),
]


def run_dynamic() -> list[dict]:
    from tools.builtin.files.state import FileLedger

    results = []
    for sid, race, desc, expect_block, build in SCENARIOS:
        ledger = FileLedger()
        rec = {"id": sid, "race": race, "desc": desc, "expect_block": expect_block}
        try:
            verdict = build(ledger)
        except Exception as exc:
            rec.update({"error": repr(exc), "blocked": None, "correct": False})
            results.append(rec)
            continue
        blocked = verdict is not None
        rec.update({
            "blocked": blocked,
            "refusal": verdict[0].name if blocked else None,
            "correct": blocked == expect_block,
            "message": verdict[1] if blocked else None,
        })
        results.append(rec)
    return results


def summarize(dyn: list[dict]) -> dict:
    benign = [r for r in dyn if r.get("race") in ("benign", "irrelevant")]
    invalid = [r for r in dyn if r.get("race") == "invalidating"]
    errs = [r for r in dyn if r.get("error")]
    false_reject = [r for r in benign if r.get("blocked")]
    false_allow = [r for r in invalid if not r.get("blocked")]
    nb, ni = len(benign) or 1, len(invalid) or 1
    return {
        "benign_total": len(benign),
        "invalidating_total": len(invalid),
        "error_total": len(errs),
        "false_reject_count": len(false_reject),
        "false_reject_rate": round(len(false_reject) / nb, 4),
        "false_allow_count": len(false_allow),
        "false_allow_rate": round(len(false_allow) / ni, 4),
        "false_reject_ids": [r["id"] for r in false_reject],
        "false_allow_ids": [r["id"] for r in false_allow],
        "error_ids": [r["id"] for r in errs],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    static = classify_guard()
    dyn = run_dynamic()
    summary = summarize(dyn)
    report = {
        "hermes_root": str(HERMES_ROOT),
        "paper": "arXiv:2609.29522",
        "static_classification": static,
        "dynamic": dyn,
        "summary": summary,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 74)
    print("提交门禁精度审计 — Hermes vs arXiv:2609.29522")
    print("=" * 74)
    print("\n[1] 静态分类（AST 解析）")
    for e in static.get("evidence", []):
        print("   -", e)
    if static.get("error"):
        print("   !! ", static["error"])
    print(f"   → 判定守卫类型: {static.get('kind')} = {static.get('verdict_zh')} "
          f"(置信度 {static.get('confidence')})")
    print("   论文基准（benign race 上的误拦率）: "
          "G_e=100% / G_v=80% / G_p=0%")

    print("\n[2] 动态实测（跑真安装的 FileLedger.decide）")
    for r in dyn:
        if r.get("error"):
            print(f"   !! {r['id']:<32} ERROR {r['error']}")
            continue
        mark = "OK " if r["correct"] else "!! "
        print(f"   {mark}{r['id']:<32} race={r['race']:<11} "
              f"blocked={str(r['blocked']):<5} expect={str(r['expect_block']):<5} "
              f"{r.get('refusal') or ''}")
        if not r["correct"]:
            print(f"        → {r['desc']}")

    print("\n[3] 汇总")
    print(f"   benign/irrelevant {summary['benign_total']} 个 → 误拦 "
          f"{summary['false_reject_count']} 个（{summary['false_reject_rate']:.0%}）")
    print(f"   invalidating {summary['invalidating_total']} 个 → 漏放 "
          f"{summary['false_allow_count']} 个（{summary['false_allow_rate']:.0%}）")
    if summary["error_total"]:
        print(f"   !! 场景执行报错 {summary['error_total']} 个: {summary['error_ids']}")
    if summary["false_reject_ids"]:
        print(f"   误拦场景: {summary['false_reject_ids']}")
    if summary["false_allow_ids"]:
        print(f"   漏放场景: {summary['false_allow_ids']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
