#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
结论可复现性审计 / conclusion replayability audit

问题：agent 把自己的结论（"本机实测 56 项不一致"、"负控 30/30 PASS"）写进 SKILL.md 和
台账（research_queue.json）。但**系统会变**：技能被部署、闸门被改、配置被调。
写下的数字之后**不再复现**，而没有任何机制报警 —— 读技能的人会把过期数字当真。

本审计只读，不改任何东西。exit code 恒 0（它是审计工具，不是门禁）。

四个检测面：
  A. 自指污染 (SELF_REFERENTIAL)
     审计脚本的作用域包含它自己所在的技能目录 -> 部署/修改自己就会改变它测的数字。
     ★ 用 AST 判断「真正的路径常量」，不匹配 docstring/散文里的词。
  B. 数字不再复现 (STALE_NUMBER)
     SKILL.md 里写死的实测数字，与当前脚本实际输出对不上（脚本可重跑时）。
  C. 双台账不一致 (LEDGER_DISAGREEMENT)
     SKILL.md 声称的负控计数 vs research_queue.json 里记的计数不一致。
  D. 不可复现的结论 (UNREPLAYABLE)
     声称"本机实测"但既没有脚本、也没记可重跑的命令 -> 结论不可复现。

用法:
    python3 conclusion_replay_audit.py [--json] [--quiet]
"""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
HERMES_SKILLS = HOME / ".hermes" / "skills"
# ★ 允许用环境变量重定向（负控脚本需要指向 fixture 树）
RESEARCH = Path(os.environ.get("HERMES_RESEARCH_DIR", str(HERMES_SKILLS / "research")))
QUEUE = Path(os.environ.get("HERMES_QUEUE_FILE",
                            str(HOME / ".hermes" / "self-improvement" / "research_queue.json")))

# 技能名 -> 实际可执行脚本（用于重跑对账）
REPLAYABLE = {
    "agent-skill-deployment-parity-2026": {
        "script": "skill_parity_audit.py",
        "metrics": [
            ("三方不一致", r"三方不一致\(需处理\)\s*:\s*(\d+)"),
            ("RUNTIME_AHEAD", r"^\s*RUNTIME_AHEAD\s*:?\s*(\d+)\s*$"),
            ("UNTRACKED_REPO", r"^\s*UNTRACKED_REPO\s*:?\s*(\d+)\s*$"),
            ("UNTRACKED_RUNTIME", r"^\s*UNTRACKED_RUNTIME\s*:?\s*(\d+)\s*$"),
            ("闸门会触发", r"闸门会触发\s*:\s*(\d+)"),
            ("闸门静默跳过", r"闸门静默跳过\s*:\s*(\d+)"),
        ],
    },
}

# SKILL.md 里这些数字的**精确**声明形态。
# ★ 必须是「该指标自己的计数」，不能是比率/被跳过数/别的指标数。
CLAIM_PATTERNS = {
    "三方不一致": [
        r"三方不一致[^0-9\n|]{0,30}(\d{2,4})",
        r"(\d{2,4})\s*项三方不一致",
        r"(\d{2,4})\s*项不一致",
        r"实测本机\s*(\d{2,4})\s*项",
    ],
    "闸门会触发": [
        r"闸门会触发[^0-9\n|]{0,20}(\d{1,3})",
    ],
    "闸门静默跳过": [
        r"闸门静默跳过[^0-9\n|]{0,20}(\d{1,3})",
        r"漏掉\s*(\d{1,3})\s*/\s*\d{1,3}",
    ],
    "RUNTIME_AHEAD": [
        # 只取「指标名 后跟计数」的形态，排除 "30 / 35 被跳过" 这类比率
        r"RUNTIME_AHEAD[^0-9\n|]{0,30}(\d{1,3})\s*(?=\||$|（|\()",
        r"`RUNTIME_AHEAD`[^0-9\n|]{0,30}(\d{1,3})",
    ],
}

# 各指标的**别名 + 数字相对别名的方向**。
# direction="after"  -> 数字在别名之后
# direction="before" -> 数字在别名之前（如 "56 项三方不一致"）
# 用「就近归属」代替行级正则：一个数字归属到**离它最近且方向兼容**的那个别名。
METRIC_ALIASES = {
    "三方不一致": [(r"三方不一致", "after"), (r"项三方不一致", "before"), (r"项不一致", "before")],
    "闸门会触发": [(r"闸门会触发", "after")],
    "闸门静默跳过": [(r"闸门静默跳过", "after"), (r"漏掉", "after")],
    "RUNTIME_AHEAD": [(r"RUNTIME_AHEAD", "after")],
}

# 这些行形态必须被排除（比率行 / 声明性文字）
CLAIM_EXCLUDE_COMMON = re.compile(
    r"被跳过|跳过|项断言|PASS|FAIL|负控|skill dirs|目录"
)

# 所有被跟踪指标的别名（用于识别「这一行的数字属于别的指标」）
ALL_METRIC_ALIASES = [
    "三方不一致", "闸门会触发", "闸门静默跳过", "RUNTIME_AHEAD",
    "CONFLICT", "REPO_AHEAD", "UNTRACKED_REPO", "UNTRACKED_RUNTIME",
    "live_grew", "live_shrank", "same_size_diff_content",
]

# 数字候选：排除小数（1.0）、版本号（v2.1）、编号（arXiv:2609.29522）
NUM_RE = re.compile(r"(?<![\w.:v\-])(\d{1,4})(?![\w.])")
RATIO_RE = re.compile(r"(\d{1,4})\s*/\s*(\d{1,4})")


def _other_metric_exclude(metric):
    r"""
    构造「别指标的别名 + 数字」的排除正则，**排除当前指标自己的别名**。

    ★ 踩过的坑：第一版把 `UNTRACKED_\w+\s*\|?\s*\*?\d` 直接放进全局排除，
      结果 `| ├ UNTRACKED_REPO ... | **13** |` 这一行**永远被跳过**
      → 指标自己的行也被排掉了 → **漏报**（假阴性）。
    → 排除必须是**相对于当前指标**的：只排除别的指标的行。
    """
    own = set(re.findall(r"[A-Za-z_]+|[\u4e00-\u9fff]+", metric))
    pats = []
    for alias in ALL_METRIC_ALIASES:
        if alias in own:
            continue
        pats.append(re.escape(alias) + r"\s*\|?\s*\*?\d")
    if not pats:
        return None
    return re.compile("|".join(pats))


def read_text(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def run_script(path, timeout=300):
    try:
        r = subprocess.run(
            [sys.executable, str(path)],
            capture_output=True, text=True, timeout=timeout,
            cwd=str(path.parent),
        )
        return r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return ""
    except Exception as e:
        return f"__ERROR__ {e}"


def ast_path_constants(script_text):
    """
    用 AST 抽出「真正的字符串常量」——排除 docstring。
    ★ 静态分类器不能用字符串匹配代码里的散文：docstring 里出现 "skills"
      不代表脚本真的扫描 skills 目录。
    """
    try:
        tree = ast.parse(script_text)
    except SyntaxError:
        return []

    # 收集所有 docstring 节点 id（要跳过）
    doc_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                doc_ids.add(id(body[0].value))

    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in doc_ids:
                continue
            out.append(node.value)
    return out


def self_referential_scope(script_text):
    """
    判断脚本的作用域是否包含它自己所在的技能目录。
    判据（基于 AST 常量）：
      1. 出现了 skills / research 根路径片段（且无 ".."）
      2. 且脚本会**遍历**该根（rglob/glob/walk/iterdir/iglob）
    只有两者同时成立才算自指 —— 光有路径常量不够。
    """
    consts = ast_path_constants(script_text)
    path_frags = []
    for c in consts:
        if len(c) > 200:
            continue
        if re.search(r"skills|research", c) and ".." not in c:
            path_frags.append(c)

    if not path_frags:
        return False, ""

    # 是否遍历目录
    walk_calls = re.findall(
        r"\.(rglob|iglob|glob|walk|iterdir)\s*\(", script_text)
    if not walk_calls:
        return False, ""

    # 证据只取**短的**路径常量（长的是散文残留）
    good = sorted({f for f in path_frags if len(f) <= 80}, key=len)
    ev = "; ".join(good[:3]) if good else ""
    return True, (f"walk={sorted(set(walk_calls))} consts={ev}")


def find_negative_control_claims(skill_md):
    out = []
    pats = [
        r"(\d+)\s*项断言\s*/\s*(\d+)\s*PASS",
        r"(\d+)\s*/\s*(\d+)\s*PASS",
        r"负控[^0-9\n]{0,12}(\d+)\s*/\s*(\d+)\s*PASS",
    ]
    for p in pats:
        for m in re.finditer(p, skill_md):
            out.append((m.group(0).strip(), int(m.group(1)), int(m.group(2))))
    return out


def claimed_values(skill_md, metric):
    """
    抽该指标的声明值 —— 用**行内就近归属**（same-line nearest attribution）。

    为什么不用"全文档最近别名"：那会把同文档里毫不相干的数字（年份、URL 里的编号、
    行数、章节号）全吸进来 —— 实测 claimed 集膨胀到 20+ 个噪声值。
    为什么不用行级正则：行级正则漏得离谱（实测漏掉表格形态
    "| `RUNTIME_AHEAD`（live 更新） | **35** |"），而且会把比率行读成指标计数。

    规则：
      1. 候选数字必须与别名**在同一行**（或表格行的同一 `|` 单元段内）；
      2. 同一行有多个别名时，取**距离最近**的那个；
      3. 方向兼容（after: 别名在前；before: 别名在后）；
      4. 比率（30/35）里的分子分母整体跳过。
    """
    aliases = METRIC_ALIASES.get(metric, [])
    if not aliases:
        return {}

    # 收集所有别名位置
    alias_pos = []
    for rx, direction in aliases:
        for m in re.finditer(rx, skill_md):
            alias_pos.append((m.start(), m.end(), direction, m.group(0)))
    if not alias_pos:
        return {}

    # 比率区间（整体跳过其内部的数字）
    ratio_spans = [(m.start(), m.end()) for m in RATIO_RE.finditer(skill_md)]

    vals = {}
    for m in NUM_RE.finditer(skill_md):
        ns, ne, val = m.start(), m.end(), int(m.group(1))
        # 落在比率区间里的数字 -> 跳过（那是分子/分母，不是独立计数）
        if any(s <= ns < e for s, e in ratio_spans):
            continue

        # 数字所在行
        ls = skill_md.rfind("\n", 0, ns) + 1
        le = skill_md.find("\n", ne)
        if le == -1:
            le = len(skill_md)
        line = skill_md[ls:le]

        # 只考虑**同一行**内的别名
        cands = []
        for a_s, a_e, direction, a_text in alias_pos:
            if a_s < ls or a_e > le:
                continue
            if direction == "after" and ns >= a_e:
                dist = ns - a_e
            elif direction == "before" and ne <= a_s:
                dist = a_s - ne
            else:
                continue
            cands.append((dist, a_text, direction))
        if not cands:
            continue
        cands.sort()
        if CLAIM_EXCLUDE_COMMON.search(line):
            continue
        # 排除「这一行的数字属于别的指标」的行
        other_rx = _other_metric_exclude(metric)
        if other_rx is not None and other_rx.search(line):
            continue
        vals.setdefault(str(val), line.strip()[:120])
    return vals


def main():
    argv = sys.argv[1:]
    as_json = "--json" in argv

    findings = []

    queue_by_id = {}
    if QUEUE.exists():
        try:
            d = json.loads(QUEUE.read_bytes().decode("utf-8", "replace"), strict=False)
            for e in d.get("new_entries", []):
                if e.get("id"):
                    queue_by_id[e["id"]] = e
        except Exception:
            pass

    skills = []
    if RESEARCH.is_dir():
        for p in sorted(RESEARCH.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                skills.append(p)

    for sp in skills:
        name = sp.name
        skill_md_path = sp / "SKILL.md"
        skill_md = read_text(skill_md_path) if skill_md_path.exists() else ""
        scripts_dir = sp / "scripts"
        script_files = sorted(scripts_dir.glob("*.py")) if scripts_dir.is_dir() else []

        # ===== A. 自指污染 =====
        for sf in script_files:
            if "negative_test" in sf.name or sf.name.startswith("test_") or "selftest" in sf.name:
                continue
            hit, ev = self_referential_scope(read_text(sf))
            if hit:
                findings.append({
                    "class": "SELF_REFERENTIAL",
                    "skill": name,
                    "script": str(sf.relative_to(RESEARCH)),
                    "detail": ("审计脚本的作用域包含它自己所在的技能目录 "
                               "-> 部署/修改本技能会改变本审计输出的数字"),
                    "evidence": ev,
                    "severity": "high",
                })

        # ===== B. 数字不再复现 =====
        if name in REPLAYABLE and script_files:
            spec = REPLAYABLE[name]
            target = scripts_dir / spec["script"]
            if target.exists():
                out = run_script(target)
                if out and not out.startswith("__ERROR__"):
                    actual = {}
                    for metric, rx in spec["metrics"]:
                        m = re.search(rx, out, re.MULTILINE)
                        if m:
                            actual[metric] = int(m.group(1))
                    for metric in actual:
                        claimed = claimed_values(skill_md, metric)
                        wrong = sorted(int(v) for v in claimed if int(v) != actual[metric])
                        if wrong:
                            findings.append({
                                "class": "STALE_NUMBER",
                                "skill": name,
                                "metric": metric,
                                "claimed": wrong,
                                "actual": actual[metric],
                                "detail": ("SKILL.md 里写死的实测数字与现在重跑脚本的实际输出对不上 "
                                           "-> 结论已过期，读技能的人会把过期数字当真"),
                                "evidence": "; ".join(
                                    f"claimed={v} ({claimed[str(v)]})" for v in sorted(claimed)),
                                "severity": "high",
                            })

        # ===== C. 双台账不一致 =====
        qe = queue_by_id.get(name)
        if qe and skill_md:
            qnc = qe.get("negative_control")
            claims = find_negative_control_claims(skill_md)
            if qnc and claims:
                m = re.search(r"(\d+)\s*/\s*(\d+)", str(qnc))
                if m:
                    qp, qt = int(m.group(1)), int(m.group(2))
                    doc_pass = None
                    for ctext, a, b in claims:
                        if a == b:
                            doc_pass = (a, b, ctext)
                            break
                    if doc_pass and (doc_pass[0] != qp or doc_pass[1] != qt):
                        findings.append({
                            "class": "LEDGER_DISAGREEMENT",
                            "skill": name,
                            "detail": ("同一技能的负控计数在 SKILL.md 和 research_queue.json 里不一致 "
                                       "-> 两份台账已经分叉，不知道该信哪份"),
                            "evidence": (f"SKILL.md={doc_pass[0]}/{doc_pass[1]} ({doc_pass[2]!r}) "
                                         f"queue={qp}/{qt}"),
                            "severity": "medium",
                        })

        # ===== D. 不可复现的结论 =====
        if skill_md and re.search(r"本机实测|实测", skill_md):
            has_script = bool(script_files)
            has_cmd = bool(re.search(r"```bash|```sh|python3\s+[^\s]*\.py", skill_md))
            if not has_script and not has_cmd:
                findings.append({
                    "class": "UNREPLAYABLE",
                    "skill": name,
                    "detail": ("SKILL.md 声称本机实测结论，但既没有脚本、也没记可重跑的命令 "
                               "-> 结论无法复现，无法判断它是否还成立"),
                    "evidence": "no script, no replay command",
                    "severity": "low",
                })

    by_class = {}
    for f in findings:
        by_class[f["class"]] = by_class.get(f["class"], 0) + 1

    report = {
        "research_skill_dirs": len(skills),
        "findings_total": len(findings),
        "by_class": by_class,
        "findings": findings,
    }

    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 74)
    print("结论可复现性审计 / conclusion replayability audit")
    print("=" * 74)
    print(f"research 技能目录 : {len(skills)}")
    print(f"finding 总数      : {len(findings)}")
    if by_class:
        print()
        print("-- 分类 --")
        for k, v in sorted(by_class.items()):
            print(f"   {k:<24} {v}")
    if findings:
        print()
        print("-- 逐项明细 --")
        for f in findings:
            print(f"   [{f['class']:<22}] {f['skill']}")
            if f.get("metric"):
                print(f"        metric={f['metric']}")
            if f.get("script"):
                print(f"        script={f['script']}")
            print(f"        {f['detail']}")
            print(f"        evidence: {f.get('evidence','')}")
    else:
        print()
        print("   （无 finding）")
    print()
    print("注：本脚本只读，退出码恒 0（审计工具，不是门禁）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
