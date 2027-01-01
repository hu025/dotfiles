#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
结论可复现性审计器 —— 负控 / negative control

三层验收（缺一层都算没验）：
  A. 分类逻辑   —— 构造正例/反例，验证每个检测面的判据
  B. 假阳性防御 —— 专测「字符串里的词不是判据」「比率不是计数」两类已知坑
  C. 链路通     —— 已知真件必须被检出；变异真实数据 → finding 必须出现/消失
  D. 通用不变量 —— 不针对任何已知 bug，只要求「改动必须真的生效」

用法: python3 conclusion_replay_negative_test.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT = HERE / "conclusion_replay_audit.py"

PASS, FAIL = 0, 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}")


def run_audit(research_dir, queue_file):
    env = dict(os.environ)
    env["HERMES_RESEARCH_DIR"] = str(research_dir)
    env["HERMES_QUEUE_FILE"] = str(queue_file)
    r = subprocess.run([sys.executable, str(AUDIT), "--json"],
                       capture_output=True, text=True, env=env, timeout=300)
    try:
        return json.loads(r.stdout)
    except Exception as e:
        return {"_error": str(e), "_stdout": r.stdout[:400], "_stderr": r.stderr[-400:]}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_skill(root, name, skill_md="", scripts=None, q=None, queue_path=None):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    if skill_md:
        write(d / "SKILL.md", skill_md)
    for fname, body in (scripts or {}).items():
        write(d / "scripts" / fname, body)
    if q is not None and queue_path is not None:
        entries = json.loads(queue_path.read_text(encoding="utf-8"))
        entries["new_entries"].append(q)
        queue_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    return d


print("=" * 74)
print("负控 / negative control — 结论可复现性审计器")
print("=" * 74)

# ───────────────────────── A. 分类逻辑（fixture） ─────────────────────────
print("\n[A] 分类逻辑（构造 fixture）")

tmp = Path(tempfile.mkdtemp(prefix="replay_nc_"))
root = tmp / "research"
qpath = tmp / "queue.json"
write(qpath, json.dumps({"new_entries": []}, ensure_ascii=False))

# A1: 自指脚本（作用域含 skills 根 + 遍历）-> 必须报 SELF_REFERENTIAL
selfref = '''
import os
from pathlib import Path
SKILLS = Path.home() / ".hermes" / "skills"
def scan():
    for p in SKILLS.rglob("SKILL.md"):
        yield p
'''
# A2: 非自指脚本（不扫 skills）-> 不得报
nonref = '''
import os
from pathlib import Path
TARGET = Path("/tmp/whatever")
def scan():
    for p in TARGET.glob("*.txt"):
        yield p
'''
# A3: docstring 里有 "skills" 但代码不扫 -> 不得报（★字符串里的词不是判据）
prose = '''
"""
This tool scans skills directories for drift.
We rglob over the skills tree to find issues.
"""
import os
def helper(x):
    return x
'''
make_skill(root, "case-selfref", "x", {"a.py": selfref})
make_skill(root, "case-nonref", "x", {"a.py": nonref})
make_skill(root, "case-prose", "x", {"a.py": prose})

rep = run_audit(root, qpath)
sr = {f["skill"] for f in rep.get("findings", []) if f["class"] == "SELF_REFERENTIAL"}
check("A1 自指脚本必须被检出", "case-selfref" in sr, f"got={sorted(sr)}")
check("A2 非自指脚本不得被报", "case-nonref" not in sr, f"got={sorted(sr)}")
check("A3 docstring 里的 skills 不得触发（散文不是判据）", "case-prose" not in sr, f"got={sorted(sr)}")

# A4/A5: STALE_NUMBER —— 构造一个已知输出、可重跑的技能
REPLAY_SCRIPT = '''
print("三方不一致(需处理)        : 7")
print("   RUNTIME_AHEAD        3")
'''
write(root / "agent-skill-deployment-parity-2026" / "scripts" / "skill_parity_audit.py",
      REPLAY_SCRIPT)
# 声明 99（错） -> 必须报 STALE_NUMBER
make_skill(root, "agent-skill-deployment-parity-2026",
           "本机实测 99 项三方不一致。\n")
rep = run_audit(root, qpath)
sn = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
check("A4 过期数字必须被检出", len(sn) >= 1, f"got={len(sn)}")
check("A4b 过期数字应指认正确指标", any(f.get("metric") == "三方不一致" for f in sn),
      f"got={[f.get('metric') for f in sn]}")

# A6: 声明数字与实际一致 -> 不得报 STALE_NUMBER
write(root / "agent-skill-deployment-parity-2026" / "SKILL.md",
      "本机实测 7 项三方不一致。\n")
rep = run_audit(root, qpath)
sn2 = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
check("A6 一致的数字不得被报（假阳性防线）", len(sn2) == 0, f"got={[f.get('evidence') for f in sn2]}")

# A7/A8: LEDGER_DISAGREEMENT
make_skill(root, "agent-skill-deployment-parity-2026", "负控：30 项断言 / 30 PASS\n")
rep = run_audit(root, qpath)
lg = [f for f in rep.get("findings", []) if f["class"] == "LEDGER_DISAGREEMENT"]
check("A7 台账缺失不得误报不一致", len(lg) == 0, f"got={len(lg)}")

write(qpath, json.dumps({"new_entries": [
    {"id": "agent-skill-deployment-parity-2026", "status": "completed",
     "negative_control": "28/28 PASS"}]}, ensure_ascii=False))
rep = run_audit(root, qpath)
lg = [f for f in rep.get("findings", []) if f["class"] == "LEDGER_DISAGREEMENT"]
check("A8 SKILL.md(30/30) 与 queue(28/28) 不一致必须被检出", len(lg) == 1, f"got={len(lg)}")

write(qpath, json.dumps({"new_entries": [
    {"id": "agent-skill-deployment-parity-2026", "status": "completed",
     "negative_control": "30/30 PASS"}]}, ensure_ascii=False))
rep = run_audit(root, qpath)
lg = [f for f in rep.get("findings", []) if f["class"] == "LEDGER_DISAGREEMENT"]
check("A9 两份台账一致时不得报（假阳性防线）", len(lg) == 0, f"got={len(lg)}")

# A10/A11: UNREPLAYABLE
make_skill(root, "case-unrep", "本机实测：xx 指标为 yy。\n")
rep = run_audit(root, qpath)
ur = {f["skill"] for f in rep.get("findings", []) if f["class"] == "UNREPLAYABLE"}
check("A10 无脚本无命令的实测结论必须被检出", "case-unrep" in ur, f"got={sorted(ur)}")

make_skill(root, "case-replayable", "本机实测：xx。\n```bash\npython3 scripts/a.py\n```\n")
rep = run_audit(root, qpath)
ur = {f["skill"] for f in rep.get("findings", []) if f["class"] == "UNREPLAYABLE"}
check("A11 记了可重跑命令的不得被报（假阳性防线）", "case-replayable" not in ur, f"got={sorted(ur)}")

# ───────────────── B. 假阳性防御（专测已知坑） ─────────────────────────
print("\n[B] 假阳性防御（已知坑）")

tmp2 = Path(tempfile.mkdtemp(prefix="replay_fp_"))
root2 = tmp2 / "research"
q2 = tmp2 / "queue.json"
write(q2, json.dumps({"new_entries": []}, ensure_ascii=False))
write(root2 / "agent-skill-deployment-parity-2026" / "scripts" / "skill_parity_audit.py",
      REPLAY_SCRIPT)
# B1: 比率行「30 / 35 被跳过」不得被当成 RUNTIME_AHEAD 的计数
make_skill(root2, "agent-skill-deployment-parity-2026",
           "实测本机 7 项三方不一致。\n"
           "RUNTIME_AHEAD 中被跳过 : 30/35\n"
           "闸门静默跳过 : 50\n")
rep = run_audit(root2, q2)
sn = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
b1 = [f for f in sn if f.get("metric") == "RUNTIME_AHEAD"]
check("B1 比率行不得被读成指标计数", len(b1) == 0, f"got={[f.get('evidence') for f in b1]}")
# B2: 但真的过期要能报出来
make_skill(root2, "agent-skill-deployment-parity-2026",
           "实测本机 7 项三方不一致。\n"
           "| `RUNTIME_AHEAD`（live 更新） | **9** |\n")
rep = run_audit(root2, q2)
sn = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
b2 = [f for f in sn if f.get("metric") == "RUNTIME_AHEAD"]
check("B2 表格里的过期指标计数仍必须被检出", len(b2) == 1, f"got={[f.get('evidence') for f in b2]}")

# B2b: ★ 指标**自己**的行不得被排除（假阴性防线）
# 回归：全局排除 `UNTRACKED_\w+\s*\|?\s*\*?\d` 会把 UNTRACKED_REPO 自己的行也排掉
make_skill(root2, "agent-skill-deployment-parity-2026",
           "实测本机 7 项三方不一致。\n"
           "| ├ `UNTRACKED_REPO`（repo 有、live 无） | **13** |\n"
           "| ├ `RUNTIME_AHEAD`（live 更新） | **35** |\n")
rep = run_audit(root2, q2)
sn = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
b2b = [f for f in sn if f.get("metric") == "RUNTIME_AHEAD"]
check("B2b 指标自己的行不得被排除（不能漏报）",
      len(b2b) == 1 and 35 in b2b[0].get("claimed", []),
      f"got={[f.get('claimed') for f in b2b]}")

# B2c: 同一行里别的指标的计数不得被算到本指标头上
make_skill(root2, "agent-skill-deployment-parity-2026",
           "实测本机 7 项三方不一致。\n"
           "真实分布是 `RUNTIME_AHEAD 35 / REPO_AHEAD 1 / CONFLICT 0`\n")
rep = run_audit(root2, q2)
sn = [f for f in rep.get("findings", []) if f["class"] == "STALE_NUMBER"]
b2c = [f for f in sn if f.get("metric") == "RUNTIME_AHEAD"]
check("B2c 同行里别的指标的计数不得被算到本指标",
      len(b2c) == 0 or set(b2c[0].get("claimed", [])) <= {"35"},
      f"got={[f.get('claimed') for f in b2c]}")

# B3: 空目录 / 空队列 -> 不能崩
tmp3 = Path(tempfile.mkdtemp(prefix="replay_empty_"))
rep = run_audit(tmp3 / "nonexistent", tmp3 / "none.json")
check("B3 空/不存在的输入必须优雅退出（不崩、不假阳性）",
      "_error" not in rep and rep.get("findings_total") == 0, f"got={rep}")

# B4: 队列文件是坏的 JSON -> 不能崩
tmp4 = Path(tempfile.mkdtemp(prefix="replay_badq_"))
r4 = tmp4 / "research"
r4.mkdir(parents=True)
write(tmp4 / "bad.json", "{not json at all")
rep = run_audit(r4, tmp4 / "bad.json")
check("B4 坏队列文件必须被容忍", "_error" not in rep, f"got={rep}")

# B5: 中文技能名不能被误判
tmp5 = Path(tempfile.mkdtemp(prefix="replay_cn_"))
r5 = tmp5 / "research"
make_skill(r5, "中文技能名测试", "本机实测。\n")
write(tmp5 / "q.json", json.dumps({"new_entries": []}, ensure_ascii=False))
rep = run_audit(r5, tmp5 / "q.json")
check("B5 中文技能名不得崩溃", "_error" not in rep, f"got={rep}")

# ───────────────── C. 链路通（真实安装 + 变异） ─────────────────────────
print("\n[C] 链路通（真实安装 / 已知真件 / 变异真实数据）")

REAL_RESEARCH = Path.home() / ".hermes" / "skills" / "research"
REAL_QUEUE = Path.home() / ".hermes" / "self-improvement" / "research_queue.json"

# C1: 真实安装必须能跑通且不崩
rep_real = run_audit(REAL_RESEARCH, REAL_QUEUE)
check("C1 真实安装必须跑通（不崩）", "_error" not in rep_real,
      f"got={rep_real.get('_error')} {rep_real.get('_stderr','')}")
real_total = rep_real.get("findings_total", 0)
check("C2 真实安装必须跑出非零 finding（读到了真实数据）", real_total > 0, f"got={real_total}")

# C3: 已知真件必须被检出 —— 用**自建的确定性fixture**，不要依赖真实安装的现状。
#
# ★ 教训（本轮实测撞到）：这三条曾经断言「真实安装里的 parity 技能当前有
#   过期数字 / 双台账不一致」。后来**同一批工作的后一轮把那两个问题修好了**，
#   于是 C3/C4 变成 FAIL —— 但**审计器是对的，fixture 是过期的**。
#   一条依赖「真实仓库当前仍然有某个bug」的断言，本质上是在断言
#   「这个bug永远别被修」。修 bug 反而让测试红。
#   → 负控必须自建 fixture（构造已知真件），不能借用真实安装的现状。
#   → 唯一例外是「检查真实安装必须仍然能跑通」（C1/C2），那条不依赖具体bug。
_FX = Path(tempfile.mkdtemp(prefix="replay_knownpos_"))
make_skill(
    _FX, "knownpos-skill",
    skill_md=(
        "# KnownPos\n\n"
        "本机实测三方不一致（需处理）: 7\n"
        "RUNTIME_AHEAD: 3\n"
        "闸门会触发: 2\n"
        "负控 30/30 PASS\n"
    ),
    scripts={"knownpos_audit.py": (
        "print('三方不一致(需处理) : 99')\n"
        "print('RUNTIME_AHEAD : 5')\n"
        "print('闸门会触发 : 8')\n"
    )},
    q={"id": "knownpos-skill", "negative_control": "28/28 PASS"},
    queue_path=_FX / "q.json",
)
rep_fx = run_audit(_FX / "knownpos-skill", _FX / "q.json")
fx_findings = rep_fx.get("findings", [])
fx_classes = {f["class"] for f in fx_findings}
check("C3 已知真件：自建fixture的过期数字必须被检出", "STALE_NUMBER" in fx_classes,
      f"got={sorted(fx_classes)}")
check("C4 已知真件：自建fixture的双台账不一致必须被检出",
      "LEDGER_DISAGREEMENT" in fx_classes, f"got={sorted(fx_classes)}")
# 真实安装上：自指污染仍然成立（它是结构性事实，不依赖某个待修的bug）
real_findings = rep_real.get("findings", [])
kp = {f["class"] for f in real_findings if f["skill"] == "agent-skill-deployment-parity-2026"}
check("C5 已知真件：parity 技能的自指污染必须被检出",
      "SELF_REFERENTIAL" in kp, f"got={sorted(kp)}")

# C6: 变异真实数据 —— 改 SKILL.md 里的数字，看 finding 是否跟着变
parity_md = REAL_RESEARCH / "agent-skill-deployment-parity-2026" / "SKILL.md"
if parity_md.exists():
    orig = parity_md.read_text(encoding="utf-8")
    backup = parity_md.with_suffix(".md.nc_backup")
    try:
        # 把 56 改成 999（真值是 7 或别的实际值）-> 必须仍被检出（且 claimed 变化）
        mutated = orig.replace("实测本机 56 项不一致", "实测本机 999 项不一致")
        if mutated != orig:
            parity_md.write_text(mutated, encoding="utf-8")
            rep_mut = run_audit(REAL_RESEARCH, REAL_QUEUE)
            sn_mut = [f for f in rep_mut.get("findings", [])
                      if f["class"] == "STALE_NUMBER"
                      and f["skill"] == "agent-skill-deployment-parity-2026"]
            check("C6 变异真实数据后过期数字仍被检出（且 claimed 跟随变化）",
                  len(sn_mut) >= 1 and 999 in sn_mut[0].get("claimed", []),
                  f"got={[f.get('claimed') for f in sn_mut]}")
        else:
            check("C6 变异真实数据后过期数字仍被检出", False, "未找到待变异文本")
    finally:
        parity_md.write_text(orig, encoding="utf-8")
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)

    # C7: 还原后必须回到基线（变异可逆）
    rep_rev = run_audit(REAL_RESEARCH, REAL_QUEUE)
    sn_rev = [f for f in rep_rev.get("findings", [])
              if f["class"] == "STALE_NUMBER"
              and f["skill"] == "agent-skill-deployment-parity-2026"]
    check("C7 还原真实数据后回到基线（变异可逆）",
          len(sn_rev) == len([f for f in real_findings if f["class"] == "STALE_NUMBER"]),
          f"base={len([f for f in real_findings if f['class']=='STALE_NUMBER'])} "
          f"rev={len(sn_rev)}")

# ───────────────── D. 通用不变量 ─────────────────────────
print("\n[D] 通用不变量（不针对任何已知 bug）")

rep_d = run_audit(REAL_RESEARCH, REAL_QUEUE)
by_class = rep_d.get("by_class", {})
check("D1 不变量：各类计数之和 == findings_total",
      sum(by_class.values()) == rep_d.get("findings_total", -1),
      f"sum={sum(by_class.values())} total={rep_d.get('findings_total')}")
check("D2 不变量：每条 finding 都必须有 class / skill / detail",
      all(f.get("class") and f.get("skill") and f.get("detail")
          for f in rep_d.get("findings", [])))
check("D3 不变量：STALE_NUMBER 必须同时有 claimed 与 actual",
      all("claimed" in f and "actual" in f
          for f in rep_d.get("findings", []) if f["class"] == "STALE_NUMBER"))
check("D4 不变量：claimed 与 actual 不得相等（相等就不是过期）",
      all(f.get("claimed") != [f.get("actual")]
          for f in rep_d.get("findings", []) if f["class"] == "STALE_NUMBER"))
check("D5 不变量：SELF_REFERENTIAL 必须带脚本路径",
      all(f.get("script") for f in rep_d.get("findings", [])
          if f["class"] == "SELF_REFERENTIAL"))
check("D6 不变量：每个 finding 的 skill 必须真实存在于 research 树",
      all((REAL_RESEARCH / f["skill"]).is_dir() for f in rep_d.get("findings", [])))
check("D7 不变量：同一 (class, skill, metric) 不得重复出现",
      len([(f["class"], f["skill"], f.get("metric")) for f in rep_d.get("findings", [])])
      == len({(f["class"], f["skill"], f.get("metric")) for f in rep_d.get("findings", [])}))

# D8: 审计器必须是只读的 —— 跑完后真实文件树不能变
def tree_sig(p):
    items = []
    for root_, dirs, files in os.walk(p):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            fp = os.path.join(root_, f)
            try:
                items.append((os.path.relpath(fp, p), os.path.getsize(fp)))
            except OSError:
                pass
    return sorted(items)

before = tree_sig(REAL_RESEARCH)
run_audit(REAL_RESEARCH, REAL_QUEUE)
after = tree_sig(REAL_RESEARCH)
check("D8 不变量：审计器必须是只读的（跑完文件树不变）", before == after,
      f"before={len(before)} after={len(after)}")

print("\n" + "=" * 74)
print(f"负控结果: {PASS} PASS / {FAIL} FAIL")
print("=" * 74)
if FAILURES:
    print("\n失败明细:")
    for f in FAILURES:
        print("  -", f)

for d in (tmp, tmp2, tmp3, tmp4, tmp5):
    shutil.rmtree(d, ignore_errors=True)

sys.exit(1 if FAIL else 0)
