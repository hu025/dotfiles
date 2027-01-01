#!/usr/bin/env python3
"""
skill_parity_audit.py — 技能部署对等层 / skill deployment parity auditor

三方对账（对齐 Argo CD 的 orig / config / live 三方合并模型）：

    orig   = git HEAD:skills/<rel>/SKILL.md        （最后一次"已下发"状态）
    config = ~/dotfiles/skills/<rel>/SKILL.md      （期望状态 / desired state）
    live   = ~/.hermes/skills/<rel>/SKILL.md       （运行时真相 / live state）

为什么必须三方：
  只比 config vs live 是"两头瞎 diff"——无法区分
  「repo 改了所以 live 该更新」和「live 被人改了所以 repo 该更新」。
  git HEAD 天然就是免费的共同祖先（common ancestor）。

只用读操作，退出码恒 0 —— 它是审计工具不是门禁。
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

# 环境变量可覆盖（负控脚本用来在临时目录里造 fixture）
REPO = os.environ.get("HERMES_REPO") or os.path.expanduser("~/dotfiles/skills")
RUNTIME = os.environ.get("HERMES_RUNTIME") or os.path.expanduser("~/.hermes/skills")
REPO_GIT = os.environ.get("HERMES_REPO_GIT") or os.path.expanduser("~/dotfiles")
SKIP_DIRS = {".archive", ".curator_backups", ".hub", ".locks", "__pycache__", ".git"}

# 分类常量
IN_SYNC = "IN_SYNC"
REPO_AHEAD = "REPO_AHEAD"            # live == orig，config 变了 → 安全下发
RUNTIME_AHEAD = "RUNTIME_AHEAD"      # config == orig，live 变了 → repo 侧落后
CONFLICT = "CONFLICT"                # 三者互不相同 → 必须人工/语义合并
UNTRACKED_RUNTIME = "UNTRACKED_RUNTIME"  # live 有、repo 无 → 没有 base，不能凭空造
UNTRACKED_REPO = "UNTRACKED_REPO"    # repo 有、live 无 → 未下发
NO_LIVE = "NO_LIVE"

RESCUE_MARKER = "rescued-from-live"


def git_blob_sha(content: bytes) -> str:
    """git blob 的 SHA-1（与 git ls-tree 的 objectname 可直接比较）。"""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(content))
    h.update(content)
    return h.hexdigest()


def git_ls_tree(repo_git: str):
    """一次性拿到 HEAD 里 skills/ 下所有 blob 的 (rel_path, sha)。"""
    out = {}
    try:
        # ★ core.quotePath=false：git 默认把非 ASCII 路径转义成 \344\270\255...，
        #   不关掉它，中文技能路径**全部匹配不上** → head 永远是 None →
        #   所有中文技能都被误判成 CONFLICT/NO_BASE。（负控 B1 实测踩到）
        r = subprocess.run(
            ["git", "-c", "core.quotePath=false", "ls-tree", "-r", "HEAD", "--", "skills/"],
            cwd=repo_git, capture_output=True, text=True, timeout=120,
        )
    except Exception:
        return out
    if r.returncode != 0:
        return out
    for line in r.stdout.splitlines():
        # <mode> blob <sha>\t<path>
        if "\t" not in line:
            continue
        meta, path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) != 3 or parts[1] != "blob":
            continue
        if not path.startswith("skills/"):
            continue
        rel = path[len("skills/"):]
        out[rel] = parts[2]
    return out


def git_worktree_dirty(repo_git: str):
    """skills/ 下是否有未提交的改动 → config != HEAD。"""
    try:
        r = subprocess.run(
            ["git", "status", "--porcelain", "--", "skills/"],
            cwd=repo_git, capture_output=True, text=True, timeout=120,
        )
        return bool(r.stdout.strip())
    except Exception:
        return False


def git_path_history(repo_git: str, rel_skill_dir: str):
    """返回该技能路径在 git 历史里出现过的 (commit, blob_sha) 列表，最新在前。

    ★ 为什么要历史而不是只用 HEAD：
      HEAD 是「最后一次**提交**」，不一定是「最后一次**下发**」。
      仓库里 commit 了但没下发的技能，运行时内容会比 HEAD **旧**；
      反过来，运行时改了但没回写仓库的技能，运行时内容会比 HEAD **新**。
      拿 HEAD 当 base 会把方向判反（实测 dotfiles-evolution 就是这种）。
      正解：找出 live 与 config 各自对应的历史 commit，再用**祖先关系**定方向。
    """
    out = []
    path = f"skills/{rel_skill_dir}/SKILL.md"
    try:
        r = subprocess.run(
            ["git", "-c", "core.quotePath=false", "log", "--format=%H", "--", path],
            cwd=repo_git, capture_output=True, text=True, timeout=120,
        )
    except Exception:
        return out
    if r.returncode != 0:
        return out
    for commit in r.stdout.split():
        try:
            b = subprocess.run(
                ["git", "-c", "core.quotePath=false", "rev-parse", f"{commit}:{path}"],
                cwd=repo_git, capture_output=True, text=True, timeout=60,
            )
        except Exception:
            continue
        if b.returncode == 0 and b.stdout.strip():
            out.append((commit, b.stdout.strip()))
    return out


def is_ancestor(repo_git: str, ancestor: str, descendant: str):
    """ancestor 是否是 descendant 的祖先（git merge-base --is-ancestor）。"""
    if not ancestor or not descendant or ancestor == descendant:
        return ancestor == descendant
    try:
        r = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo_git, capture_output=True, text=True, timeout=60,
        )
        return r.returncode == 0
    except Exception:
        return False


def walk_skills(root):
    """返回 {rel_path: abs_path_to_SKILL.md}，跳过噪声目录。"""
    out = {}
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if "SKILL.md" not in filenames:
            continue
        rel = os.path.relpath(dirpath, root)
        out[rel] = os.path.join(dirpath, "SKILL.md")
    return out


def read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except Exception:
        return None


def sync_gate_would_fire(src_dir, dst_dir):
    """复刻 bin/sync-skills 的下发闸门：find $src -name '*.md' -newer $dst。

    闸门拿 $dst（目录）的 mtime 比 —— 这正是它漏掉大部分漂移的原因。
    """
    if not os.path.isdir(src_dir) or not os.path.isdir(dst_dir):
        return False
    try:
        r = subprocess.run(
            ["find", src_dir, "-name", "*.md", "-newer", dst_dir],
            capture_output=True, text=True, timeout=60,
        )
    except Exception:
        return False
    return bool(r.stdout.strip())


def heading_dupes(text):
    """同一文件里重复的二级标题 —— 无损行级 merge 的典型产物。"""
    hs = re.findall(r"^##\s+(.+?)\s*$", text, flags=re.M)
    seen, dup = set(), []
    for h in hs:
        if h in seen:
            dup.append(h)
        else:
            seen.add(h)
    return dup


def drift_direction(rbytes, lbytes):
    """live 相对 repo 的漂移方向。

    RUNTIME_AHEAD 不等于「live 更大」——live 也可能比 repo **小**
    （运行时内容被截断/回退过）。这两种方向要分开报：
    前者通常是「新增了知识」，后者通常是「内容退化」，处理方式相反。
    """
    if rbytes is None or lbytes is None:
        return "n/a"
    d = len(lbytes) - len(rbytes)
    if d > 0:
        return "live_grew"
    if d < 0:
        return "live_shrank"
    return "same_size_diff_content"


def audit(repo=REPO, runtime=RUNTIME, repo_git=REPO_GIT):
    repo_map = walk_skills(repo)
    live_map = walk_skills(runtime)
    head_map = git_ls_tree(repo_git)
    dirty = git_worktree_dirty(repo_git)

    findings = []
    all_rels = sorted(set(repo_map) | set(live_map))

    for rel in all_rels:
        rp = repo_map.get(rel)
        lp = live_map.get(rel)
        rbytes = read_bytes(rp) if rp else None
        lbytes = read_bytes(lp) if lp else None
        rel_head = rel + "/SKILL.md"
        head_sha = head_map.get(rel_head)
        # ★ 必须在任何分支之前初始化 —— 否则 repo 缺失时（UNTRACKED_*）
        #   下面引用 base_sha 会 UnboundLocalError（负控 A6 实测抓到）
        base_sha, base_commit, base_kind = None, None, None

        # --- 三方分类 ---
        if rbytes is None and lbytes is None:
            continue
        if rbytes is None:
            cls = UNTRACKED_RUNTIME
        elif lbytes is None:
            cls = UNTRACKED_REPO
        else:
            r_sha = git_blob_sha(rbytes)
            l_sha = git_blob_sha(lbytes)
            if r_sha == l_sha:
                cls = IN_SYNC
            else:
                # 历史里找 live 与 config 各自对应的 commit
                hist = git_path_history(repo_git, rel)
                live_commits = [c for c, s in hist if s == l_sha]
                config_commits = [c for c, s in hist if s == r_sha]

                base_sha, base_commit, base_kind = None, None, None
                if live_commits:
                    # base = 历史上内容与 live 相同的那个 commit（最后一次已下发状态）
                    base_commit = live_commits[0]
                    base_sha = l_sha
                    base_kind = "history_match"
                    if config_commits:
                        if any(is_ancestor(repo_git, base_commit, cc)
                               for cc in config_commits):
                            # repo 在下发之后又前进过 → repo 更新，该下发
                            cls = REPO_AHEAD
                        elif any(is_ancestor(repo_git, cc, base_commit)
                                 for cc in config_commits):
                            # live 在下发之后又前进过 → live 更新，该回写
                            cls = RUNTIME_AHEAD
                        else:
                            # 两边各自演进，分叉 → 真冲突
                            cls = CONFLICT
                    else:
                        # config 是未提交的工作区改动，live 有下发基线
                        # → 两边可能都动了 → 需三方合并
                        cls = CONFLICT
                        base_kind = "config_uncommitted"
                elif config_commits:
                    # live 的内容**从未进过仓库** → live 是带外改动（直接改了运行时）
                    # 方向仍可判定：看 repo 是不是停在该路径的最新 commit
                    #   repo == 最新 commit → repo 没动，动了的是 live → RUNTIME_AHEAD
                    #   repo 有未提交改动 → 两边都可能动了 → CONFLICT
                    base_kind = "live_out_of_band"
                    newest_path_blob = hist[0][1] if hist else None
                    if newest_path_blob is not None and r_sha == newest_path_blob:
                        cls = RUNTIME_AHEAD
                    else:
                        cls = CONFLICT
                        base_kind = "live_out_of_band + repo_dirty"
                else:
                    # 两边都没有历史 → 无 base，不能凭空造
                    base_kind = "no_base"
                    cls = CONFLICT

        if cls == IN_SYNC:
            continue

        text = ""
        if lbytes is not None:
            text = lbytes.decode("utf-8", "replace")
        elif rbytes is not None:
            text = rbytes.decode("utf-8", "replace")

        dup_headings = heading_dupes(text)
        rescue_count = text.count(RESCUE_MARKER)
        gate_fire = sync_gate_would_fire(
            os.path.join(repo, rel) if rp else os.path.join(repo, "__no_such__"),
            os.path.join(runtime, rel),
        )

        findings.append({
            "rel": rel,
            "class": cls,
            "repo_bytes": len(rbytes) if rbytes is not None else None,
            "live_bytes": len(lbytes) if lbytes is not None else None,
            "delta_bytes": (len(lbytes) - len(rbytes))
                           if (rbytes is not None and lbytes is not None) else None,
            # 漂移方向：live 变大了 / 变小了 / 字节数相同但内容不同
            "drift_direction": drift_direction(rbytes, lbytes),
            "head_blob": head_sha,
            "has_base": base_sha is not None,
            "base_kind": base_kind,
            "base_commit": (base_commit or "")[:12],
            "sync_gate_fires": gate_fire,
            "rescue_markers": rescue_count,
            "dup_headings": dup_headings[:5],
            "dup_heading_count": len(dup_headings),
        })

    # --- 运行时同名副本（Hermes 加载时会报 name/path 冲突）---
    leaf = {}
    for rel, p in live_map.items():
        leaf.setdefault(rel.split("/")[-1], []).append(rel)
    name_collisions = {k: v for k, v in leaf.items() if len(v) > 1}

    summary = {
        "repo_skill_dirs": len(repo_map),
        "runtime_skill_dirs": len(live_map),
        "repo_git_skills_dirty": dirty,
        "out_of_sync_total": len(findings),
        "by_class": {},
        "sync_gate_blind": sum(1 for f in findings if not f["sync_gate_fires"]),
        "sync_gate_fires": sum(1 for f in findings if f["sync_gate_fires"]),
        "runtime_ahead_gate_blind": sum(
            1 for f in findings
            if f["class"] == RUNTIME_AHEAD and not f["sync_gate_fires"]),
        "runtime_ahead_total": sum(1 for f in findings if f["class"] == RUNTIME_AHEAD),
        "runtime_ahead_shrunk": sum(
            1 for f in findings
            if f["class"] == RUNTIME_AHEAD and f["drift_direction"] == "live_shrank"),
        "runtime_ahead_grew": sum(
            1 for f in findings
            if f["class"] == RUNTIME_AHEAD and f["drift_direction"] == "live_grew"),
        "files_with_rescue_marker": sum(1 for f in findings if f["rescue_markers"] > 0),
        "files_with_dup_headings": sum(1 for f in findings if f["dup_heading_count"] > 0),
        "name_collision_groups": len(name_collisions),
    }
    for f in findings:
        summary["by_class"][f["class"]] = summary["by_class"].get(f["class"], 0) + 1

    return {
        "summary": summary,
        "findings": findings,
        "name_collisions": name_collisions,
    }


def render_text(report):
    s = report["summary"]
    lines = []
    lines.append("=" * 74)
    lines.append("技能部署对等层审计 / skill deployment parity audit")
    lines.append("=" * 74)
    lines.append(f"repo(dotfiles) skill dirs : {s['repo_skill_dirs']}")
    lines.append(f"runtime(.hermes) skill dirs: {s['runtime_skill_dirs']}")
    lines.append(f"dotfiles skills/ 未提交改动 : {s['repo_git_skills_dirty']}")
    lines.append(f"三方不一致(需处理)        : {s['out_of_sync_total']}")
    lines.append("")
    lines.append("-- 三方分类（orig=git HEAD / config=dotfiles / live=.hermes）--")
    for k in (REPO_AHEAD, RUNTIME_AHEAD, CONFLICT, UNTRACKED_RUNTIME, UNTRACKED_REPO):
        if s["by_class"].get(k):
            lines.append(f"   {k:20s} {s['by_class'][k]}")
    lines.append("")
    lines.append("-- 下发闸门盲区（bin/sync-skills 的 find -newer 会静默跳过）--")
    lines.append(f"   闸门会触发        : {s['sync_gate_fires']}")
    lines.append(f"   闸门静默跳过      : {s['sync_gate_blind']}")
    lines.append(f"   RUNTIME_AHEAD 中被跳过 : "
                 f"{s['runtime_ahead_gate_blind']}/{s['runtime_ahead_total']}")
    lines.append("")
    lines.append("-- 无损行级 merge 的残留痕迹 --")
    lines.append(f"   含 rescued-from-live 标记的文件 : {s['files_with_rescue_marker']}")
    lines.append(f"   含重复二级标题的文件           : {s['files_with_dup_headings']}")
    lines.append(f"   运行时同名副本组数             : {s['name_collision_groups']}")
    lines.append("")
    lines.append("-- 逐项明细（按类内字节差绝对值降序）--")
    for f in sorted(report["findings"],
                    key=lambda x: (x["class"], -abs(x["delta_bytes"] or 0))):
        d = f["delta_bytes"]
        ds = f"{d:+d}" if d is not None else "n/a"
        lines.append(
            f"   [{f['class']:18s}] {f['rel']}")
        lines.append(
            f"        repo={f['repo_bytes']} live={f['live_bytes']} delta={ds} "
            f"base={'yes' if f['has_base'] else 'NO'} "
            f"gate={'FIRES' if f['sync_gate_fires'] else 'blind'}"
            + (f" rescue={f['rescue_markers']}" if f["rescue_markers"] else "")
            + (f" dupH={f['dup_heading_count']}" if f["dup_heading_count"] else "")
        )
    if report["name_collisions"]:
        lines.append("")
        lines.append("-- 运行时同名副本（加载冲突）--")
        for k, v in report["name_collisions"].items():
            lines.append(f"   {k}: {v}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="机器可读 JSON")
    ap.add_argument("--quiet", action="store_true", help="只出分类摘要")
    ap.add_argument("--class", dest="cls", default=None,
                    help="只显示某一类")
    args = ap.parse_args()

    report = audit()
    if args.cls:
        report["findings"] = [f for f in report["findings"] if f["class"] == args.cls]

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.quiet:
        s = report["summary"]
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0
    print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
