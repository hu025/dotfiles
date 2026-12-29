#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oracle_strength_audit.py — 断言强度 / oracle 判别力审计器

为什么需要它（2026-12-29 新建）
--------------------------------
本机的「验证器」有两类：
  (A) **审计器 / 门禁脚本**（auditor / gate / lint）：判定别的东西有没有问题。
  (B) **负控脚本**（negative_test / test_*）：证明审计器的判定逻辑本身没坏。

文献已经证明这一层最容易被写成空转：
  - arXiv:2606.18168（86,156 个 agent 写的 test patch）：**80.2% 只有弱断言或没有断言信号**。
    「有 test 文件」不等于「有验证强度」。
  - arXiv:2612.22284：断言强度分五级；**最高 30% 的断言只检查「值存在」**；
    全行覆盖但零 mutant 被杀的文件很常见 → 覆盖率与变异测试在「空洞处」互相矛盾。
  - arXiv:2608.17214（oracle anchoring）：**期望值如果来自被测系统本身 → 比较被抵消 → oracle 永不失败**。
  - arXiv:2608.26183（refusal-site liveness）：把 verifier 的「拒绝点」逐个删掉，
    **112 个拒绝点里 75 个删掉后测试全绿**（0.330）。作者还记录：
    **「我自己的测量工具 7 次在什么都没测的情况下报成功，其中 4 个就是为检测这类问题造的，
    有 1 个还返回了完美的 1.000」**。

本机已知的对应痛点（来自既有技能记录）：
  - 契约漂移审计器初版 **43 条 finding 里只有 8 条是真问题**（假阳性率 74%）。
  - 有过「技能版脚本报了 P0 但 exit 0」「传错参数静默扫 0 章」的 **fail-open 门禁**。

所以本审计器测三件事，全部可在本机量出数字：

  1. **失败可达性（fail-open 检测）**：脚本报了 FAIL / 打印了 finding，
     但 `main()` 被裸调用（没 `sys.exit(main())`）或 main 恒 `return 0`
     → **调用方看 exit code 永远看到成功**。这是最硬的真问题。

  2. **断言强度分级**（照 2612.22284 的五级）：tautology / weak(只查存在) /
     value(比具体值) / mock / assertion-free。

  3. **拒绝点存活率（refusal-site liveness，照 2608.26183 的删除算子）**：
     对每个 (审计器, 负控) 配对，逐个把审计器里的「拒绝点」变体掉，
     再跑负控 —— 负控**仍然全绿** ⇒ 这个拒绝点**没有任何测试覆盖**，
     审计器可以悄悄不再报这一类问题而没人发现。

用法：
  python3 oracle_strength_audit.py            # 扫描本机全部受管脚本
  python3 oracle_strength_audit.py --json     # 机器可读
  python3 oracle_strength_audit.py --liveness # 只跑拒绝点存活率（较慢）

退出码：0 = 没有 P0（可达性无 fail-open）；1 = 存在 P0。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 受管范围

# 本机自己写的门禁/审计脚本所在目录。**故意排除** vendored 的第三方技能语料
#（red-teaming / OWASP / microsoft-office / comfyui 等），那些不是本机的判定器。
SEARCH_ROOTS = [
    Path.home() / ".hermes" / "scripts",
    Path.home() / ".hermes" / "skills" / "research",
    Path.home() / ".hermes" / "self-improvement",
    Path.home() / ".hermes" / "novels",
    Path.home() / "dotfiles" / "skills" / "research",
]

# 排除：vendored 语料、镜像副本目录、以及与「验证器」无关的脚本
EXCLUDE_SUBSTR = (
    "red-teaming", "mukul975", "Anthropic-Cybersecurity",
    "microsoft-office", "comfyui", "anthropic",
    "/skills/research/research/",       # 逐字节镜像副本目录（已知 66 份重复）
)

SUBJECT_RE = re.compile(r"(audit|analyzer|analyse|analyze|lint|gate|prefilter|verify_all|_verify)\w*\.py$")
TEST_RE = re.compile(r"(negative_test|negative_control|mutation_test|test_.*audit|test_.*lint|test_.*gate|_test\.py)$")

# --------------------------------------------------------------- 门禁判定（谁真的消费 exit code）
#
# ★ 2026-12-29 重要修正：初版把**所有** main() 恒 return 0 的脚本都报成 P0 fail-open，
#   结果 42 条里混进了大量「动作脚本」（建书、登录、发消息、跑 pipeline）——
#   这些脚本本来就不该用退出码表达失败，报它们是**假阳性**。
#   「fail-open」只对**门禁**成立，而门禁的判据是：**它的退出码真的被人消费**。
#
# 门禁消费 exit code 的判据（照 arXiv:2612.22284 的 oracle 立场 + 本机实际用法）：
#   1. 脚本名/技能文档表明它是**审计/门禁/校验**（audit|lint|gate|verify|check|prefilter）
#      —— 它的产出是「有没有问题」的判定，不是副作用。
#   2. 调用方显式消费退出码（`$?` / `&&` / `||` / `check_call` / `returncode` / `rc !=`）
#      —— 或它自己就是一个负控（负控的退出码就是契约）。

# 消费退出码的证据形态
EXIT_CONSUMED_RE = re.compile(
    r"\$\?|\$EXITCODE|\bexit_code\b\s*[!=<>]|\breturncode\b\s*[!=<>]|\brc\s*[!=<>]|"
    r"\bcheck_call\b|\bcheck_output\b|&&|\|\||\bexit\s+\$\?|\|\|\s*exit"
)
# 「这个脚本是判定器」的形态（产出结论而非副作用）
GATE_NAME_RE = re.compile(
    r"(audit|analyzer|lint|gate|prefilter|verify|validator|_check|checker|"
    r"negative_test|negative_control|mutation_test|self_check|selftest|test_)"
)


@dataclass
class CheckSite:
    """一个「判定点」：脚本里能翻转通过/失败结论的一行。"""
    script: str
    lineno: int
    kind: str            # check | assert | raise | append | return_false | exit_nonzero
    name: str            # 人可读名字（check() 的第一个参数）
    expr: str            # 判定表达式原文
    strength: str = ""   # tautology | weak | value | mock | unknown
    anchored: str = ""   # spec | state | unknown
    note: str = ""


@dataclass
class RefusalSite:
    """被测对象里的「拒绝点」：一旦变体，坏输入应该不再被拒。"""
    script: str
    lineno: int
    end_lineno: int
    kind: str            # append | return_false | raise | exit_nonzero
    note: str = ""


@dataclass
class Finding:
    severity: str        # P0 | P1 | P2 | INFO
    category: str
    script: str
    lineno: int
    message: str
    detail: str = ""


# ---------------------------------------------------------------- 工具函数


def rel(p: Path | str) -> str:
    s = str(p)
    for base in (str(Path.home()),):
        s = s.replace(base + "/", "")
    return s


def is_excluded(p: Path) -> bool:
    s = str(p)
    return any(x in s for x in EXCLUDE_SUBSTR)


def read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


# ---------------------------------------------------------------- 静态分析 1：失败可达性


def build_exit_consumption_index() -> dict[str, list[str]]:
    """
    建「脚本名 → 消费其退出码的调用点」索引。

    扫遍本机可能调用脚本的地方（cron jobs.json / 脚本 / 技能文档 / 负控），
    找出形如 `python3 xxx.py` 或 `subprocess` 的调用行，
    再看该行（或紧邻行）有没有消费退出码的形态。
    """
    corpus: list[tuple[str, int, str]] = []
    files: list[str] = []
    jobs = Path.home() / ".hermes" / "cron" / "jobs.json"
    if jobs.exists():
        files.append(str(jobs))
    for root in (Path.home() / ".hermes" / "scripts",
                 Path.home() / ".hermes" / "skills",
                 Path.home() / "dotfiles" / "skills",
                 Path.home() / ".hermes" / "self-improvement"):
        if not root.is_dir():
            continue
        for dp, dn, fn in os.walk(root):
            for f in fn:
                if f.endswith((".py", ".sh", ".md")):
                    files.append(os.path.join(dp, f))
    for p in files:
        try:
            lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
        except Exception:
            continue
        for i, l in enumerate(lines, 1):
            corpus.append((p, i, l))
            # 多行 JSON 的 prompt 会被拆成多行，额外把上下文前后各 3 行也塞进来
            if i + 1 <= len(lines):
                corpus.append((p, i, " ".join(lines[max(0, i - 1):i + 4])))

    index: dict[str, list[str]] = {}
    for p, i, l in corpus:
        if not re.search(r"(python3?\s|\bsubprocess\b|\bPopen\b|\brun\()", l):
            continue
        for m in re.finditer(r"([A-Za-z0-9_\-]+\.py)", l):
            name = m.group(1)
            if EXIT_CONSUMED_RE.search(l):
                index.setdefault(name, []).append(f"{rel(p)}:{i}  {l.strip()[:160]}")
    return index


def analyse_fail_reachability(p: Path, src: str, exit_idx: dict[str, list[str]] | None = None) -> list[Finding]:
    """
    检测「报失败但 exit code 永远 0」的 fail-open 门禁。

    ★ 2026-12-29 修正（假阳性削减）：
      初版对**任何** main() 恒 return 0 的脚本都报 P0，混进了大量动作脚本。
      现在只在**该脚本确实是门禁**时才报：
        - 脚本名匹配 GATE_NAME_RE（audit/lint/gate/verify/check/prefilter/negative_test…）
          —— 它的产出是「有没有问题」的判定；
        - 且要么 (a) 它的退出码在别处被消费（exit_idx 有条目），
                要么 (b) 它本身就是负控/自检脚本（退出码就是它的契约）。
      动作脚本（建书、登录、发消息、跑 pipeline）不在此列 ——
      它们用退出码表达失败本来就不对，但那是**设计选择**不是 fail-open 缺陷。
    """
    out: list[Finding] = []
    if "def main(" not in src:
        return out

    name = p.name
    is_gate_by_name = bool(GATE_NAME_RE.search(name))
    exit_consumed = bool(exit_idx and exit_idx.get(name))
    is_self_contract = bool(re.search(r"(negative|mutation|self_check|selftest|_test)", name))

    if not is_gate_by_name:
        # 不是判定器 → 最多记 INFO，不算缺陷
        return out
    if not (exit_consumed or is_self_contract):
        return out

    # A. 裸调用 main()
    for m in re.finditer(r'if\s+__name__\s*==\s*["\']__main__["\']\s*:\s*(?:\n\s*)?([^\n#]+)', src):
        stmt = m.group(1).strip()
        if re.match(r'^main\s*\(\s*\)\s*$', stmt) and "sys.exit" not in stmt:
            out.append(Finding(
                "P0", "fail-open-gate", rel(p),
                src[:m.start()].count("\n") + 1,
                "门禁裸调用 main()，main 的返回值被丢弃 → 退出码恒为 0",
                "调用方按 exit code 判定时永远看到成功。修法：sys.exit(main()) 且 main 返回非零。",
            ))
            break

    # B. main 恒 return 0
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == "main"):
            continue
        rets = [n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value is not None]
        if not rets:
            continue
        vals = []
        for r in rets:
            try:
                vals.append(ast.literal_eval(r.value))
            except Exception:
                vals.append(None)
        non_zero_exit = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "SystemExit"
            for n in ast.walk(node)
        )
        raises = any(isinstance(n, ast.Raise) for n in ast.walk(node))
        if vals and all(v == 0 for v in vals) and not non_zero_exit and not raises:
            out.append(Finding(
                "P0", "fail-open-gate", rel(p),
                min(r.lineno for r in rets),
                "门禁 main() 只 return 0 且无 raise/SystemExit(非零) → 退出码恒为 0",
                "审计器即使报出问题也无法让调用方感知。",
            ))
        break
    return out


# ---------------------------------------------------------------- 静态分析 2：断言强度


WEAK_PAT = re.compile(
    r"\bis\s+not\s+None\b|\bis\s+None\b|\bnot\s+in\b|\bbool\s*\(|"
    r"\blen\s*\(|\btruthy\b|\btruthy\b|\bexists\b|\bnon[-_ ]?empty\b"
)
VALUE_PAT = re.compile(r"(==|!=|>=|<=|>|<|\bcontains\b|\bstartswith\b|\bendswith\b|\bmatch\b)")
TAUTO_PAT = re.compile(r"^\s*assert\s+True\s*$|==\s*([A-Za-z_][\w\.]*)\s*$")
MOCK_PAT = re.compile(r"call_count|called_once|assert_called|\bmock\b")


def _norm_expr(e: str) -> str:
    """归一化表达式，用于「两边是不是同一个东西」的比较。"""
    return re.sub(r"[\s'\"()]", "", e)


def classify_strength(expr: str, kind: str) -> str:
    e = expr.strip()
    if kind == "raise":
        return "value"          # raise 是强判定
    if kind in ("exit_nonzero",):
        return "value"
    # 真同义反复只有两种形态：
    #   (a) assert True / assert 1
    #   (b) X == X（两边归一化后完全相同）
    # ★ 2026-12-29 修正：初版把「got == want」「r2.returncode == rl.EXIT_BUSY」
    #   「STORE_DELIM == A.ENTRY_DELIMITER」全报成 tautology —— 那是假阳性。
    #   got/want 是两个不同来源，模块常量是独立期望值，都是**强判定**。
    if re.match(r"^\s*assert\s+True\s*$", e) or re.match(r"^\s*assert\s+(1|0)\s*$", e):
        return "tautology"
    m = re.match(r"^(.+?)\s*(==|!=)\s*(.+)$", e)
    if m and _norm_expr(m.group(1)) == _norm_expr(m.group(3)):
        return "tautology"
    if MOCK_PAT.search(e):
        return "mock"
    if VALUE_PAT.search(e):
        return "value"
    if WEAK_PAT.search(e):
        return "weak"
    return "unknown"


def classify_anchoring(expr: str) -> str:
    """
    照 arXiv:2608.17214 的 oracle anchoring：
    期望值来自被测系统本身 → state-anchored（比较被抵消，oracle 永不失败）。

    ★ 2026-12-29 修正：初版用「左右两边出现同名标识符」判 state，
      把 `A.fingerprint(e1) == A.fingerprint(e2)`（两个**不同**输入，
      是完全正常的判别断言）报成 state-anchored —— 假阳性。
    正确判据是**同一性**：比较的两侧归一化后是否完全相同。
      相同 → state（自比较，恒等，任何输入都成立）
      不同 → spec / unknown（正常判别）
    """
    m = re.match(r"^(.+?)\s*(==|!=)\s*(.+)$", expr.strip())
    if not m:
        return "unknown"
    lhs, rhs = m.group(1).strip(), m.group(3).strip()
    if _norm_expr(lhs) == _norm_expr(rhs):
        return "state"
    if re.match(r'^["\'\[\{].*["\'\]\}]$', rhs) or re.match(r"^[-\d\.]+$", rhs):
        return "spec"
    return "unknown"


def extract_check_sites(p: Path, src: str) -> list[CheckSite]:
    """枚举脚本里的判定点（check() / assert / raise / exit(非零)）。"""
    sites: list[CheckSite] = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return sites
    lines = src.splitlines()

    for node in ast.walk(tree):
        # check("name", cond, ...) —— 负控脚本的主要判定形态
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "check":
            if len(node.args) >= 2:
                name = ""
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    name = node.args[0].value
                expr = ""
                try:
                    expr = ast.unparse(node.args[1])
                except Exception:
                    expr = ""
                kind = "check"
                st = classify_strength(expr, kind)
                an = classify_anchoring(expr)
                sites.append(CheckSite(rel(p), node.lineno, kind, name, expr, st, an))
        # assert 语句
        elif isinstance(node, ast.Assert):
            try:
                expr = ast.unparse(node.test)
            except Exception:
                expr = ""
            st = classify_strength(expr, "assert")
            an = classify_anchoring(expr)
            sites.append(CheckSite(rel(p), node.lineno, "assert", "", expr, st, an))
        # raise —— 强拒绝点
        elif isinstance(node, ast.Raise):
            expr = ""
            try:
                expr = ast.unparse(node)
            except Exception:
                pass
            sites.append(CheckSite(rel(p), node.lineno, "raise", "", expr, "value", "spec"))
        # sys.exit(非零)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "exit":
            val = None
            try:
                val = ast.literal_eval(node.args[0]) if node.args else None
            except Exception:
                pass
            if isinstance(val, int) and val != 0:
                sites.append(CheckSite(rel(p), node.lineno, "exit_nonzero", "",
                                      ast.unparse(node), "value", "spec"))
    return sites


# ---------------------------------------------------------------- 静态分析 3：拒绝点枚举


def extract_refusal_sites(p: Path, src: str) -> list[RefusalSite]:
    """
    枚举被测对象里的「拒绝点」—— 变体掉之后坏输入本应不再被拒。

    只认四种高置信形态：
      - findings.append(...)   —— 记一条问题
      - return False           —— 判定函数说「不合格」
      - raise XError(...)      —— 直接拒绝
      - sys.exit(非零)          —— 终止并失败
    """
    sites: list[RefusalSite] = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return sites
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("append", "extend"):
            recv = node.func.value
            name = recv.id if isinstance(recv, ast.Name) else ""
            if any(k in name.lower() for k in ("finding", "issue", "problem", "error", "violation", "defect", "hit", "warn")):
                sites.append(RefusalSite(rel(p), node.lineno, node.end_lineno or node.lineno,
                                         "append", name))
        elif isinstance(node, ast.Return):
            if isinstance(node.value, ast.Constant) and node.value.value is False:
                sites.append(RefusalSite(rel(p), node.lineno, node.end_lineno or node.lineno, "return_false"))
        elif isinstance(node, ast.Raise):
            sites.append(RefusalSite(rel(p), node.lineno, node.end_lineno or node.lineno, "raise"))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "exit":
            val = None
            try:
                val = ast.literal_eval(node.args[0]) if node.args else None
            except Exception:
                pass
            if isinstance(val, int) and val != 0:
                sites.append(RefusalSite(rel(p), node.lineno, node.end_lineno or node.lineno, "exit_nonzero"))
    # 去重（append 嵌套可能重复登记）
    seen = set()
    uniq = []
    for s in sites:
        k = (s.lineno, s.end_lineno, s.kind)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(s)
    return uniq


def mutate_site(src: str, site: RefusalSite) -> str | None:
    """把一个拒绝点变体掉（删除算子）。返回 None 表示无法安全变体。"""
    lines = src.splitlines(keepends=True)
    lo, hi = site.lineno - 1, (site.end_lineno or site.lineno)
    if lo < 0 or hi > len(lines):
        return None
    block = "".join(lines[lo:hi])
    if site.kind == "append":
        repl = "pass  # MUTATED: refusal site neutralised\n"
    elif site.kind == "return_false":
        repl = "return True  # MUTATED: refusal site neutralised\n"
    elif site.kind == "raise":
        repl = "pass  # MUTATED: refusal site neutralised\n"
    elif site.kind == "exit_nonzero":
        repl = "sys.exit(0)  # MUTATED: refusal site neutralised\n"
    else:
        return None
    # 多行语句里含缩进，取第一行的缩进
    indent = re.match(r"^\s*", block).group(0)
    new = indent + repl.lstrip()
    return "".join(lines[:lo]) + new + "".join(lines[hi:])


# ---------------------------------------------------------------- 动态：拒绝点存活率


def run_script(path: Path, cwd: Path, timeout: int = 90) -> tuple[int, str]:
    try:
        r = subprocess.run([sys.executable, str(path)], cwd=str(cwd),
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "")[-4000:]
    except subprocess.TimeoutExpired:
        return -9, "TIMEOUT"
    except Exception as e:  # noqa: BLE001
        return -8, f"ERROR: {e}"


def find_pairs() -> list[tuple[Path, Path]]:
    """
    自动配对 (被测审计器, 负控脚本)：同一 scripts 目录里，
    名字像审计器（*audit*.py / *analyzer*.py / *lint*.py / *gate*.py）
    且不是负控；负控 = 名字含 negative / mutation / test_*。
    """
    pairs = []
    seen_dirs = set()
    for root in SEARCH_ROOTS:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            d = Path(dirpath)
            if str(d) in seen_dirs:
                continue
            seen_dirs.add(str(d))
            if is_excluded(d):
                continue
            scripts = [d / f for f in filenames if f.endswith(".py")]
            if not scripts:
                continue
            subjects = [p for p in scripts
                        if SUBJECT_RE.search(p.name) and not TEST_RE.search(p.name)
                        and not p.name.startswith("test_")]
            tests = [p for p in scripts
                     if TEST_RE.search(p.name) or "negative" in p.name.lower()
                     or p.name.startswith("test_")]
            if not subjects or not tests:
                continue
            for t in tests:
                # 负控文件名里若带了被测名就优先配它
                best = None
                for s in subjects:
                    stem = s.stem
                    if stem in t.name or stem.split("_")[0] in t.name:
                        best = s
                        break
                if best is None and len(subjects) == 1:
                    best = subjects[0]
                if best is not None:
                    pairs.append((best, t))
    # 去重
    uniq = []
    seen = set()
    for s, t in pairs:
        k = (str(s), str(t))
        if k in seen:
            continue
        seen.add(k)
        uniq.append((s, t))
    # ★ 2026-12-29 性能修正：~/dotfiles/skills/research 下有 ~/.hermes/skills/research 的
    #   逐字节镜像副本，两边测出来数字完全一样但要跑两遍。
    #   按 (被测文件名, 负控文件名) 去重，只保留 ~/.hermes 那一侧。
    dedup = []
    seen_pair = set()
    for s, t in uniq:
        k = (s.name, t.name)
        if k in seen_pair:
            continue
        seen_pair.add(k)
        dedup.append((s, t))
    return dedup


def liveness_scan(pairs, verbose: bool = True) -> dict:
    """
    对每个 (被测, 负控) 配对：
      1) 基线：把整个 scripts 目录复制到临时目录，跑负控 → 必须 exit 0（绿基线）
      2) 逐个变体拒绝点 → 跑负控
         - 负控非零 ⇒ 该拒绝点**有测试覆盖**
         - 负控仍为 0 ⇒ 该拒绝点**无覆盖**（审计器可以悄悄不报这一类）
      3) 每轮都用**独立临时目录**（2026-12-28 教训：基线/变异/还原必须分目录，否则数字对不上）

    ★ 2026-12-29 性能修正：初版对**每个拒绝点**都 copytree 一整个目录，
      27 组配对 × ~10 个拒绝点 = 200+ 次全目录复制 + 200+ 次子进程，
      实测跑不完 900 秒超时。改为：
      每个配对**只复制一次**目录，之后在同一个工作目录里
      「还原原文件 → 写入变体 → 跑 → 还原」循环。
      这仍满足「同一时刻目录里只有一个版本」的要求
      （污染的根源是同目录里同时存在两份同名脚本，而不是「用同一个目录」）。
      每轮前清 __pycache__，避免 .pyc 缓存导致跑的其实是旧代码。
    """
    results = {"pairs": [], "covered": 0, "uncovered": 0, "skipped_sites": 0}
    for subject, test in pairs:
        sdir = subject.parent
        entry = {
            "subject": rel(subject), "test": rel(test),
            "status": "ok", "sites": 0, "covered": 0, "uncovered": 0, "notes": [],
        }
        src = read(subject)
        sites = extract_refusal_sites(subject, src)
        if not sites:
            entry["status"] = "no_refusal_sites"
            entry["notes"].append("被测对象里没有可枚举的拒绝点（无法做存活率测量）")
            results["pairs"].append(entry)
            continue

        work = Path(tempfile.mkdtemp(prefix="ora_work_"))
        try:
            shutil.copytree(sdir, work / "scripts", dirs_exist_ok=True)
            target = work / "scripts" / subject.name
            test_file = work / "scripts" / test.name

            def clear_pycache():
                for pc in (work / "scripts").rglob("__pycache__"):
                    shutil.rmtree(pc, ignore_errors=True)

            # 基线
            clear_pycache()
            rc, out = run_script(test_file, work / "scripts")
            if rc != 0:
                entry["status"] = "baseline_not_green"
                entry["notes"].append(f"基线负控 exit={rc}（不是绿基线，无法测存活率）：{out[-300:]}")
                results["pairs"].append(entry)
                continue

            for site in sites:
                mut = mutate_site(src, site)
                if mut is None:
                    results["skipped_sites"] += 1
                    continue
                target.write_text(mut, encoding="utf-8")
                clear_pycache()
                rc2, out2 = run_script(test_file, work / "scripts")
                target.write_text(src, encoding="utf-8")   # 还原
                if rc2 == 0:
                    entry["uncovered"] += 1
                    entry["sites"] += 1
                    if verbose:
                        print(f"    UNCOVERED  {rel(subject)}:{site.lineno} ({site.kind})")
                elif rc2 in (-9, -8):
                    entry["notes"].append(f"变体跑不动（rc={rc2}），跳过 {site.lineno}")
                    results["skipped_sites"] += 1
                else:
                    entry["covered"] += 1
                    entry["sites"] += 1
            entry["status"] = "ok"
        finally:
            shutil.rmtree(work, ignore_errors=True)
        results["covered"] += entry["covered"]
        results["uncovered"] += entry["uncovered"]
        results["pairs"].append(entry)
    return results


# ---------------------------------------------------------------- 汇总


def collect_scripts() -> list[Path]:
    out = []
    seen_hash = set()
    for root in SEARCH_ROOTS:
        if not root.is_dir():
            continue
        for dp, dn, fn in os.walk(root):
            d = Path(dp)
            if is_excluded(d):
                continue
            for f in fn:
                if not f.endswith(".py"):
                    continue
                p = d / f
                try:
                    h = hashlib.sha256(read(p).encode("utf-8", "replace")).hexdigest()
                except Exception:
                    continue
                if h in seen_hash:
                    continue
                seen_hash.add(h)
                out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--liveness", action="store_true", help="只跑拒绝点存活率")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    findings: list[Finding] = []
    sites_all: list[CheckSite] = []

    scripts = collect_scripts()
    if not args.quiet:
        print(f"[扫描] 受管脚本 {len(scripts)} 个")

    # 静态两项
    exit_idx = build_exit_consumption_index()
    if not args.quiet:
        print(f"[退出码消费] 索引到 {len(exit_idx)} 个脚本的退出码被别处消费")
    for p in scripts:
        src = read(p)
        if not src:
            continue
        findings.extend(analyse_fail_reachability(p, src, exit_idx))
        sites_all.extend(extract_check_sites(p, src))

    # 断言强度统计
    strength_counts: dict[str, int] = {}
    anchor_counts: dict[str, int] = {}
    for s in sites_all:
        strength_counts[s.strength] = strength_counts.get(s.strength, 0) + 1
        anchor_counts[s.anchored] = anchor_counts.get(s.anchored, 0) + 1
    taut = [s for s in sites_all if s.strength == "tautology"]
    weak = [s for s in sites_all if s.strength == "weak"]
    state_anch = [s for s in sites_all if s.anchored == "state"]

    for s in taut:
        findings.append(Finding("P1", "tautological-assertion", s.script, s.lineno,
                                 f"同义反复断言：{s.expr[:90]}", "永远为真，等于没有判定。"))
    for s in state_anch:
        findings.append(Finding("P1", "oracle-anchoring", s.script, s.lineno,
                                 f"期望值疑似来自被测对象本身（state-anchored）：{s.expr[:90]}",
                                 "比较会被抵消 → oracle 可能永不失败（arXiv:2608.17214）。"))

    # 动态：拒绝点存活率
    pairs = find_pairs()
    live = {}
    if not args.liveness or True:
        if not args.quiet:
            print(f"[存活率] (被测,负控) 配对 {len(pairs)} 组，开始逐拒绝点变体…")
        live = liveness_scan(pairs, verbose=not args.quiet)

    for entry in live.get("pairs", []):
        if entry["uncovered"]:
            findings.append(Finding(
                "P1", "uncovered-refusal-site", entry["subject"], 0,
                f"{entry['uncovered']}/{entry['sites']} 个拒绝点没有任何测试覆盖",
                f"负控 {entry['test']} 在这些拒绝点被变体后仍然全绿 → 审计器可以悄悄不再报这一类问题。",
            ))

    report = {
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "scripts_scanned": len(scripts),
        "check_sites": len(sites_all),
        "strength_counts": strength_counts,
        "anchoring_counts": anchor_counts,
        "liveness": {
            "covered": live.get("covered", 0),
            "uncovered": live.get("uncovered", 0),
            "pairs": len(pairs),
            "per_pair": live.get("pairs", []),
        },
        "findings": [
            {"severity": f.severity, "category": f.category, "script": f.script,
             "lineno": f.lineno, "message": f.message, "detail": f.detail}
            for f in findings
        ],
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        p0 = [f for f in findings if f.severity == "P0"]
        p1 = [f for f in findings if f.severity == "P1"]
        print()
        print(f"[判定点] {len(sites_all)} 个  强度分布={strength_counts}")
        print(f"[锚定]   {anchor_counts}")
        if live:
            c, u = live.get("covered", 0), live.get("uncovered", 0)
            tot = c + u
            score = (c / tot) if tot else None
            print(f"[拒绝点存活率] {c}/{tot} 有测试覆盖" + (f" = {score:.3f}" if score is not None else "（无可测拒绝点）"))
        print()
        print(f"[P0] {len(p0)} 条")
        for f in p0:
            print(f"  {f.script}:{f.lineno}  {f.category}  {f.message}")
        print(f"[P1] {len(p1)} 条")
        for f in p1[:40]:
            print(f"  {f.script}:{f.lineno}  {f.category}  {f.message}")
        if len(p1) > 40:
            print(f"  … 另有 {len(p1)-40} 条")
        print()
        out = Path.home() / ".hermes" / "cache" / "oracle_strength_report.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[报告] {out}")
    return 1 if any(f.severity == "P0" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
