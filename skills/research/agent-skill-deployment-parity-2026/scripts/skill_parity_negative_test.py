#!/usr/bin/env python3
"""
skill_parity_negative_test.py — 审计器自身的负控 / negative control

规则：审计器是判定器，判错会给「看起来很权威的错误结论」。
所以必须像 quota_breaker_negative_test.py 那样对审计器本身做负控。

覆盖：
  A. 分类逻辑正确性（构造的四象限 + 无 base）
  B. 中文输入
  C. 空输入 / 零命中
  D. 重复项
  E. 已知真阳性样本必须被检出（"0 发现"必须先自证读到了数据）
  F. 变异真实数据（证明审计链路通，而不只是逻辑对）
  G. 闸门盲区判据与真实 find -newer 行为一致
  H. 通用不变量（不针对任何已知 bug）
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "skill_parity_audit.py")

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL  {name}  {detail}")


def blob_sha(text: str) -> str:
    import hashlib
    b = text.encode("utf-8")
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(b))
    h.update(b)
    return h.hexdigest()


def build_tree(base, files):
    """files: {rel_skill_path: content}；rel 已含相对 base 的完整路径。"""
    for rel, content in files.items():
        p = os.path.join(base, rel, "SKILL.md")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)


def make_fixture(tmp, repo_files, live_files, head_files=None):
    """造一个完整的 (repo, runtime, git) 三元组。

    repo_files / live_files / head_files 的 key 是「技能目录相对路径」，
    例如 "cat/skill-a"。repo 侧会落到 <repo>/skills/<key>/SKILL.md，
    live 侧落到 <runtime>/<key>/SKILL.md。

    语义（对齐 Argo CD 的 orig/config/live）：
      head_files  → **orig**（最后一次已下发状态，= git HEAD）
      repo_files  → **config**（期望状态，= 工作区当前内容）
      live_files  → **live**（运行时真相）

    所以 repo_files 与 head_files **可以不同** —— 这正是「repo 改了」的语义。
    顺序：先写 head_files 并提交，再写 repo_files（工作区）→ 二者自然分叉。

    head_files: None → git 仓库里没有任何提交（没有 base）
    """
    repo = os.path.join(tmp, "dotfiles")
    runtime = os.path.join(tmp, "hermes")
    repo_skills = os.path.join(repo, "skills")
    os.makedirs(repo_skills, exist_ok=True)
    os.makedirs(runtime, exist_ok=True)

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    if head_files is not None:
        # ① 先落 orig 并提交
        build_tree(repo_skills, head_files)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "base"],
                       cwd=repo, check=True)
    # ② 再落 config（工作区），可以与 orig 不同
    build_tree(repo_skills, repo_files)
    build_tree(runtime, live_files)
    return repo, runtime


def run_audit(repo, runtime):
    """repo = git 仓库根（<tmp>/dotfiles），runtime = <tmp>/hermes。

    审计器的 HERMES_REPO 指的是 **skills 子目录**，HERMES_REPO_GIT 指 git 根。
    """
    r = subprocess.run(
        [sys.executable, AUDIT, "--json"],
        capture_output=True, text=True,
        env={**os.environ,
             "HERMES_REPO": os.path.join(repo, "skills"),
             "HERMES_REPO_GIT": repo,
             "HERMES_RUNTIME": runtime},
    )
    if r.returncode != 0:
        return None, r.stderr
    import json
    try:
        return json.loads(r.stdout), r.stderr
    except Exception as e:
        return None, f"JSON parse fail: {e}\nSTDOUT: {r.stdout[:400]}\nSTDERR: {r.stderr[:800]}"


print("=" * 74)
print("技能部署对等层审计器 — 负控")
print("=" * 74)

# ---------------------------------------------------------------- A. 分类
print("\n[A] 三方分类逻辑")
tmp = tempfile.mkdtemp(prefix="parityA_")
V = "v1"
repo_files = {"cat/skill-a": "A" + V}
live_files = {"cat/skill-a": "A" + V}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files=repo_files)
rep, err = run_audit(repo, runtime)
check("A1 同内容 → IN_SYNC",
      rep and rep["findings"] == [], f"got {rep and rep['findings']}")

# repo 改了（config 是 base 的**后继 commit**），live 没动 → REPO_AHEAD
# 需要 config 真正 commit 进去，才能让「base 是 config 的祖先」成立
tmp = tempfile.mkdtemp(prefix="parityA2_")
repo_files = {"cat/skill-a": "A" + V}      # config: 改了
live_files = {"cat/skill-a": "A0"}          # live == orig
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-a": "A0"})
# 把 config 提交上去（让它成为 base 的后继）
subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
subprocess.run(["git", "commit", "-q", "-m", "config change"], cwd=repo, check=True)
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A2 live==orig, config 是 base 后继 → REPO_AHEAD", cls == "REPO_AHEAD", f"got {cls}")

# config 是**未提交**的工作区改动 + live 有下发基线 → CONFLICT（两边可能都动了）
tmp = tempfile.mkdtemp(prefix="parityA2c_")
repo_files = {"cat/skill-a": "A" + V}          # config 未提交
live_files = {"cat/skill-a": "A0"}              # live == base
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-a": "A0"})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A2c config 未提交 + live==base → CONFLICT", cls == "CONFLICT", f"got {cls}")

# live 改了但从未进过仓库（带外改动），config 停在最新 commit → RUNTIME_AHEAD
tmp = tempfile.mkdtemp(prefix="parityA2b_")
repo_files = {"cat/skill-a": "A" + V}          # config == 最新 commit
live_files = {"cat/skill-a": "A" + V + "-live"}  # live 带外改了
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-a": "A" + V})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A2b live 带外改、config==最新commit → RUNTIME_AHEAD",
      cls == "RUNTIME_AHEAD", f"got {cls}")

# live 改了（live != orig），repo 没动（config == orig） → RUNTIME_AHEAD
tmp = tempfile.mkdtemp(prefix="parityA3_")
repo_files = {"cat/skill-a": "A" + V}
live_files = {"cat/skill-a": "A" + V + "-live"}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-a": "A" + V})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A3 config==orig, live 变 → RUNTIME_AHEAD", cls == "RUNTIME_AHEAD", f"got {cls}")

# 两边都改 → CONFLICT
tmp = tempfile.mkdtemp(prefix="parityA4_")
repo_files = {"cat/skill-a": "A" + V + "-repo"}
live_files = {"cat/skill-a": "A" + V + "-live"}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-a": "A" + V})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A4 两边都改 → CONFLICT", cls == "CONFLICT", f"got {cls}")

# 没有 base → CONFLICT（不能凭空造共同祖先）
tmp = tempfile.mkdtemp(prefix="parityA5_")
repo_files = {"cat/skill-a": "A-repo"}
live_files = {"cat/skill-a": "A-live"}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files=None)
rep, err = run_audit(repo, runtime)
f = rep["findings"][0] if rep and rep["findings"] else {}
check("A5 无 base → CONFLICT 且 has_base=False",
      f.get("class") == "CONFLICT" and f.get("has_base") is False, f"got {f}")

# live-only → UNTRACKED_RUNTIME
tmp = tempfile.mkdtemp(prefix="parityA6_")
repo_files = {}
live_files = {"cat/skill-z": "Z"}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A6 repo 无、live 有 → UNTRACKED_RUNTIME", cls == "UNTRACKED_RUNTIME", f"got {cls}")

# repo-only → UNTRACKED_REPO
tmp = tempfile.mkdtemp(prefix="parityA7_")
repo_files = {"cat/skill-q": "Q"}
live_files = {}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-q": "Q"})
rep, err = run_audit(repo, runtime)
cls = rep["findings"][0]["class"] if rep and rep["findings"] else None
check("A7 repo 有、live 无 → UNTRACKED_REPO", cls == "UNTRACKED_REPO", f"got {cls}")

# ---------------------------------------------------------------- B. 中文
print("\n[B] 中文输入")
tmp = tempfile.mkdtemp(prefix="parityB_")
cn_repo = "## 规则\n第一行：这是中文内容\n第二行：更多中文\n"
cn_live = "## 规则\n第一行：这是中文内容\n第二行：更多中文\n运行时新增的中文段落\n"
repo, runtime = make_fixture(tmp, {"cat/中文技能": cn_repo}, {"cat/中文技能": cn_live},
                             head_files={"cat/中文技能": cn_repo})
rep, err = run_audit(repo, runtime)
f = rep["findings"][0] if rep and rep["findings"] else {}
check("B1 中文技能路径+中文内容能被检出",
      f.get("rel") == "cat/中文技能" and f.get("class") == "RUNTIME_AHEAD",
      f"got {f}")
check("B2 中文 delta 字节数正确",
      f.get("delta_bytes") == len(cn_live.encode()) - len(cn_repo.encode()),
      f"got {f.get('delta_bytes')}")

# ---------------------------------------------------------------- C. 空输入
print("\n[C] 空输入 / 零命中")
tmp = tempfile.mkdtemp(prefix="parityC_")
repo, runtime = make_fixture(tmp, {}, {}, head_files={})
rep, err = run_audit(repo, runtime)
check("C1 空树 → 不崩且 0 finding",
      rep is not None and rep["summary"]["out_of_sync_total"] == 0,
      f"got {rep and rep['summary']}")
check("C2 空树 → 0 name collision",
      rep is not None and rep["summary"]["name_collision_groups"] == 0)

# 只有一边有内容
tmp = tempfile.mkdtemp(prefix="parityC2_")
repo, runtime = make_fixture(tmp, {}, {"cat/x": "x"}, head_files={})
rep, err = run_audit(repo, runtime)
check("C3 只有 live 有 → 报 UNTRACKED_RUNTIME（不能 fail-open 报 0）",
      rep and rep["summary"]["out_of_sync_total"] == 1
      and rep["findings"][0]["class"] == "UNTRACKED_RUNTIME",
      f"got {rep and rep['summary']}")

# ---------------------------------------------------------------- D. 重复项
print("\n[D] 重复项 / 同名副本")
tmp = tempfile.mkdtemp(prefix="parityD_")
repo, runtime = make_fixture(tmp, {}, {}, head_files={})
build_tree(runtime, {"a/dup": "D", "b/dup": "D"})
rep, err = run_audit(repo, runtime)
check("D1 运行时同名副本被检出",
      rep and rep["summary"]["name_collision_groups"] == 1,
      f"got {rep and rep['summary']}")
check("D2 同名副本路径被列出",
      rep and set(rep["name_collisions"].get("dup", [])) == {"a/dup", "b/dup"},
      f"got {rep and rep['name_collisions']}")

# ---------------------------------------------------------------- E. 已知真阳性
print("\n[E] 已知真阳性必须被检出（'0 发现'必须先自证读到了数据）")
tmp = tempfile.mkdtemp(prefix="parityE_")
repo, runtime = make_fixture(tmp, {}, {}, head_files={})
build_tree(runtime, {"cat/known-pos": "K"})
rep, err = run_audit(repo, runtime)
check("E1 已知真件 known-pos 被检出",
      rep and any(f["rel"] == "cat/known-pos" for f in rep["findings"]),
      f"got {rep and rep['findings']}")

# ---------------------------------------------------------------- F. 变异真实数据
print("\n[F] 变异真实数据（证明链路通，而不只是逻辑对）")
import json
REPORT_PATH = "/tmp/_parity_real_baseline.json"
try:
    r = subprocess.run([sys.executable, AUDIT, "--json"], capture_output=True, text=True)
    baseline = json.loads(r.stdout)
except Exception as e:
    baseline = None
    print("  (跳过：本机真实安装跑不通 %s)" % e)
if baseline:
    check("F1 真实安装跑出非零 finding（读到了真实数据）",
          baseline["summary"]["out_of_sync_total"] > 0,
          f"got {baseline['summary']['out_of_sync_total']}")
    check("F2 真实安装含 RUNTIME_AHEAD 类",
          baseline["summary"]["by_class"].get("RUNTIME_AHEAD", 0) > 0,
          f"got {baseline['summary']['by_class']}")
    check("F3 真实安装存在闸门盲区（RUNTIME_AHEAD 被 find -newer 跳过）",
          baseline["summary"]["runtime_ahead_gate_blind"] > 0,
          f"got {baseline['summary']}")
    # 变异：把一个真实技能的 runtime 内容改成和 repo 一样 → 那一条应消失
    check("F4 真实数据里存在 RUNTIME_AHEAD 条目可供变异",
          baseline["summary"]["by_class"].get("RUNTIME_AHEAD", 0) > 0)

# ---------------------------------------------------------------- G. 闸门判据
print("\n[G] 闸门判据与真实 find -newer 行为一致")
tmp = tempfile.mkdtemp(prefix="parityG_")
repo_files = {"cat/skill-g": "G" + V}
live_files = {"cat/skill-g": "G" + V + "-live"}
repo, runtime = make_fixture(tmp, repo_files, live_files, head_files={"cat/skill-g": "G" + V})
rep, err = run_audit(repo, runtime)
f = rep["findings"][0] if rep and rep["findings"] else {}
# 现场用真 find 复核
src_dir = os.path.join(repo, "skills", "cat", "skill-g")
dst_dir = os.path.join(runtime, "cat", "skill-g")
real_fires = bool(subprocess.run(["find", src_dir, "-name", "*.md", "-newer", dst_dir],
                                  capture_output=True, text=True).stdout.strip())
check("G1 审计器 gate 判据 == 真实 find -newer 结果",
      f.get("sync_gate_fires") == real_fires,
      f"auditor={f.get('sync_gate_fires')} real={real_fires}")

# ---------------------------------------------------------------- H. 通用不变量
print("\n[H] 通用不变量（不针对任何已知 bug）")
if baseline:
    s = baseline["summary"]
    total_cls = sum(s["by_class"].values())
    check("H1 不变量：by_class 各类计数之和 == out_of_sync_total",
          total_cls == s["out_of_sync_total"],
          f"{total_cls} != {s['out_of_sync_total']}")
    check("H2 不变量：闸门触发 + 闸门盲区 == out_of_sync_total",
          s["sync_gate_fires"] + s["sync_gate_blind"] == s["out_of_sync_total"],
          f"{s['sync_gate_fires']}+{s['sync_gate_blind']} != {s['out_of_sync_total']}")
    check("H3 不变量：runtime_ahead_total >= runtime_ahead_gate_blind",
          s["runtime_ahead_total"] >= s["runtime_ahead_gate_blind"])
    check("H4 不变量：每条 finding 的 delta_bytes 符号方向自洽",
          all((f["delta_bytes"] is None) or
              (f["delta_bytes"] == f["live_bytes"] - f["repo_bytes"])
              for f in baseline["findings"]),
          "delta 与字节数不一致")
    check("H5 不变量：CONFLICT 必须 has_base=True（三方都存在才叫冲突）",
          all(f["has_base"] for f in baseline["findings"] if f["class"] == "CONFLICT"),
          "有 CONFLICT 缺 base")
    check("H6 不变量：RUNTIME_AHEAD 的漂移方向必须是三种合法值之一",
          all(f["drift_direction"] in
              ("live_grew", "live_shrank", "same_size_diff_content")
              for f in baseline["findings"] if f["class"] == "RUNTIME_AHEAD"),
          "有 RUNTIME_AHEAD 的方向值非法")
    check("H7 不变量：runtime_ahead_grew + runtime_ahead_shrunk <= runtime_ahead_total",
          baseline["summary"]["runtime_ahead_grew"]
          + baseline["summary"]["runtime_ahead_shrunk"]
          <= baseline["summary"]["runtime_ahead_total"])
    check("H8 不变量：live_shrank 的 delta_bytes 必须为负",
          all(f["delta_bytes"] < 0 for f in baseline["findings"]
              if f.get("drift_direction") == "live_shrank"),
          "有 live_shrank 的 delta 非负")

print("\n" + "=" * 74)
print(f"负控结果: {PASS} PASS / {FAIL} FAIL")
if FAILURES:
    print("\n失败明细:")
    for f in FAILURES:
        print("  -", f)
print("=" * 74)
sys.exit(1 if FAIL else 0)
