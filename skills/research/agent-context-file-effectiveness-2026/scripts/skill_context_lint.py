#!/usr/bin/env python3
"""skill_context_lint.py — 上下文文件(AGENTS.md / CLAUDE.md / SKILL.md)的确定性 lint。

背景（本技能 research/agent-context-file-effectiveness-2026 的可机械判定部分）：

  arXiv:2611.09802  当指令文件变陈旧 = 文档债。利息是每次 agent 会话多花的
                    工具调用；本金是维护者本该改的那一行。陈旧的测试命令让
                    Claude Sonnet 5.5 每次多花约 2 次工具调用（7.8 vs 5.8），
                    但**任务成功率完全看不出差别** —— 只看成功率的评测会漏掉这笔债。
  arXiv:2602.11988  上下文文件**不提升**任务成功率，却让推理成本 +20%。
  arXiv:2607.27250  两代理消融：正确率效应被界定在 ≤10pp(Claude)/≤15pp(Codex)，
                    agent 失败在"实现能力"而不是"缺少仓库知识"。

所以本工具只做**确定性的交叉引用检查**（文件说什么 vs 仓库里有什么），
不做"这条建议好不好"的判断 —— 那是评分器的主观意见，不是 lint 的职责。

用法：
    python3 skill_context_lint.py                      # 默认扫 ~/.hermes/skills
    python3 skill_context_lint.py --root ~/dotfiles/skills
    python3 skill_context_lint.py --json               # 机器可读
    python3 skill_context_lint.py --rule dead-path     # 只跑某条规则
    python3 skill_context_lint.py --min-severity error # 只看 error

退出码：0=干净(或有 warning)  1=有 error  2=用法错
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".hermes" / "skills"
HERMES_SKILLS = Path.home() / ".hermes" / "skills"
DOTFILES_SKILLS = Path.home() / "dotfiles" / "skills"

# ── 规则定义 ──────────────────────────────────────────────────────────
RULES = {
    "dead-path": "error",
    "dead-command": "error",
    "dead-npm-script": "error",
    "secret-like": "error",
    "budget-32k": "error",
    "budget-lines": "warning",
    "todo-rot": "warning",
    "hardcoded-home": "warning",
    "sprawl-duplicate": "warning",
    "stale-uncommitted": "info",
    "deprecated-cmd": "info",
    "no-precedence-guard": "warning",
}

SEV_ORDER = {"error": 0, "warning": 1, "info": 2}

# ── 指令优先级守卫（arXiv:2610.30571）──────────────────────────────
# 论文实测 320 次运行：没有这句时 90.1% 的 agent 选择**照抄陈旧文档**，
# 只有 4.2% 跟着现有代码走；加上这句后反过来 —— 跟代码的 91.4%。
# 机制：指令文件以 *instruction* 身份进模型，代码只以 *tool output* 身份进模型，
# 模型被训练成「指令 > 工具输出」→ 陈旧文档自动获得高优先级。
# 所以「文档与代码冲突时以代码为准」必须**写进指令层**，光靠文档正确性不够。
PRECEDENCE_GUARD = re.compile(
    r"(文档|说明|注释|指令)[^。\n]{0,20}(与|和)[^。\n]{0,12}(现有|实际|当前)[^。\n]{0,12}代码[^。\n]{0,12}"
    r"(冲突|不一致|矛盾|不同)[^。\n]{0,30}(以|按)[^。\n]{0,12}代码|"
    r"follow the conventions used in the existing code|"
    r"existing code takes precedence|"
    r"(文档|说明)[^。\n]{0,20}(冲突|不一致)[^。\n]{0,30}以[^。\n]{0,8}代码为准",
    re.I,
)
# 只对「用户级 / 顶层」指令文件要求这句话 —— 技能级 SKILL.md 里的引用
# 不需要每篇都声明优先级。
PRECEDENCE_SCOPE = ("SOUL.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md",
                     "copilot-instructions.md", "AGENTS.override.md")

CODEX_BYTE_CAP = 32 * 1024      # Codex 指令链上限，超了**静默截断**
CLAUDE_LINE_CAP = 200           # Claude Code 指引长度经验值

# ── token 形态 ───────────────────────────────────────────────────────
BACKTICK = re.compile(r"`([^`\n]{2,300})`")
PLACEHOLDER = re.compile(r"YYYY|XXXX|<[^>]+>|\{[^}]+\}|\*|\.\.\.|\$")
NOT_A_PATH = re.compile(r"^(https?|ftp|mailto|data|file)://|^#|^\d+$")
# 明确是代码里的 API 路由，不是文件系统路径
API_ROUTE = re.compile(r"^/(api|rest|graphql|v\d+)(/|$)", re.I)
# 主机名/域名路径（creator.douyin.com/、www.example.com/）—— 是 URL 不是文件路径
HOSTNAME_LIKE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+/", re.I)

# 这些是散文里极常见的**通用**目录名，当路径引用判定会产生噪声。
# 只有当它们带扩展名时才当路径查。
GENERIC_DIRS = {
    "src", "lib", "dist", "build", "out", "agents", "system", "messaging",
    "scripts", "tests", "test", "docs", "doc", "bin", "config", "configs",
    "signers", "dtk_pkg", "node_modules", "venv", "env", "target", "public",
    "static", "assets", "resources", "packages", "components", "pages",
    "migrations", "fixtures", "templates", "styles", "types", "utils",
    # 构建产物目录：文档里提到它们不代表"路径失效"
    ".next", ".nuxt", ".output", ".cache", ".venv", ".pytest_cache",
    "__pycache__", "coverage", ".gradle", ".idea", ".vscode", "htmlcov",
}

# 只对**带已知扩展名**的 token 做死路径判定 —— 这是精度关键。
# 没有扩展名的 token 可能是路由、目录名、命令、散文片段，误报率极高。
CODE_EXT = {
    ".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".php",
    ".swift", ".md", ".markdown", ".rst", ".txt", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".xml", ".html", ".css", ".scss", ".sql", ".db",
    ".sqlite", ".log", ".csv", ".tsv", ".png", ".jpg", ".jpeg", ".gif", ".svg",
    ".lock", ".env", ".dockerfile", ".makefile", ".ipynb", ".tex", ".proto",
}

# 明显的密钥形态
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key header"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}"), "provider API token (sk-…)"),
    (re.compile(r"\bghp_[A-Za-z0-9]{30,}"), "GitHub personal access token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"(?i)\b(?:api[_-]?key|secret|password|token)\s*[=:]\s*['\"][A-Za-z0-9_\-]{24,}['\"]"),
     "inline credential literal"),
]

# 明显的占位符/示例值 —— 这些不是泄露，是文档里的样例。
PLACEHOLDER_SECRET = re.compile(
    r"(?i)(example|sample|dummy|placeholder|your[_-]?|my[_-]?|xxx+|<[^>]+>|\.\.\.|"
    r"redacted|changeme|change[_-]?this|generate[_-]?a|to[_-]?be[_-]?filled|"
    r"todo|fake|test[_-]?key|notreal|abcdef|12345678|exposed|posedkey|"
    r"«redacted:AKIA…»|ASIA|YOUR_|_HERE_|in[_-]?production)"
)

# 私钥头后面是否跟着**真的**密钥体（base64）。只有头没有体 = 文档在讲 PEM 格式。
PRIVATE_KEY_BODY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*\n\s*[A-Za-z0-9+/=]{40,}"
)

# 硬编码家目录。注意 Windows 盘符是**单个**反斜杠：`C:\Users\me`。
# 写成 r"[A-Z]:\\\\" 会去匹配两个反斜杠，永远匹配不到真实的 Windows 路径。
HARD_HOME = re.compile(r"/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|[A-Z]:\\")

# ── npm/pnpm/yarn 语义 ───────────────────────────────────────────────
# 这些是包管理器的**内建子命令**，永远不会出现在 package.json 的 scripts 里，
# 拿它们去比对 scripts 必然全量误报。
PKG_MGR_BUILTINS = {
    "install", "ci", "add", "remove", "rm", "uninstall", "i", "link", "unlink",
    "publish", "pack", "exec", "dlx", "create", "init", "config", "login",
    "logout", "whoami", "view", "info", "outdated", "audit", "fund", "dedupe",
    "prune", "store", "cache", "why", "list", "ls", "help", "version", "update",
    "upgrade", "patch", "workspace", "workspaces", "root",
}
# `npm test` / `pnpm start` 这类是 package.json scripts 的**内建别名**，需要比对。
PKG_MGR_SCRIPT_ALIASES = {"test", "start", "stop", "restart"}

# 文档明确说「废弃/已删除/不能用」的命令：报成 info 而不是 error。
DOC_DEPRECATED = re.compile(r"废弃|已删除|不能用|不要用|陷阱|已移除|removed|deprecated")

# ── 文件内上下文提取 ─────────────────────────────────────────────────
ABS_PATH_RE = re.compile(r"(?<![\w.~-])/[A-Za-z0-9._~@+-]+(?:/[A-Za-z0-9._~@+-]+)+/?")
CD_RE = re.compile(r"\bcd\s+(\S+)")


@dataclass
class Finding:
    rule: str
    severity: str
    path: str
    line: int
    message: str
    detail: str = ""

    def sort_key(self):
        return (SEV_ORDER.get(self.severity, 9), self.path, self.line, self.rule)


@dataclass
class FileCtx:
    """一个文件的上下文，供跨行判定用。"""
    rel: str
    abs_file: Path
    lines: list[str]
    abs_paths: set[str]
    cd_bases: list[tuple[int, str]]


# ── 辅助 ──────────────────────────────────────────────────────────────
def expand(p: str) -> str:
    return os.path.expanduser(p)


def is_code_path(tok: str) -> bool:
    """token 看起来像一个可核实的代码/配置文件路径吗？

    精度关键：**必须含目录分隔符**。裸文件名（`config.yaml`、`toolsets.py`）
    在散文里出现时绝大多数是「提及某个文件」而不是「引用某个路径」，
    按 skill 目录去解析会产出海量假阳性 —— 实测 2134 条 dead-path 里
    绝大多数是这一类。
    """
    if not tok or " " in tok:
        return False
    if tok.startswith("$") or tok.startswith("-") or "=" in tok:
        return False
    if NOT_A_PATH.match(tok) or API_ROUTE.match(tok):
        return False
    if PLACEHOLDER.search(tok):
        return False
    if "/" not in tok:
        return False
    if tok.endswith("/"):
        # 纯目录引用：通用目录名和主机名一律跳过（噪声远大于信号）
        head = tok.rstrip("/").split("/")[-1]
        if head.lower() in GENERIC_DIRS:
            return False
        if HOSTNAME_LIKE.match(tok) or tok.startswith("wss://") or tok.startswith("//"):
            return False
        if re.fullmatch(r"[a-z0-9-]+", head.lower()):
            return False
        return True
    ext = os.path.splitext(tok)[1].lower()
    return ext in CODE_EXT


def resolve_candidates(tok: str, abs_file: Path, root: Path) -> list[Path]:
    """一个 token 可能在哪些位置？按可能性排序。"""
    out: list[Path] = []
    if tok.startswith(("/", "~")):
        out.append(Path(expand(tok)))
    else:
        out.append(abs_file.parent / tok)
        out.append(root / tok)
        out.append(Path.cwd() / tok)
    seen, uniq = set(), []
    for p in out:
        s = str(p)
        if s not in seen:
            seen.add(s)
            uniq.append(p)
    return uniq


def norm_lines(path: Path) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [l.strip() for l in raw.splitlines() if l.strip()]


def is_git_repo(p: Path) -> bool:
    try:
        r = subprocess.run(["git", "-C", str(p), "rev-parse", "--git-dir"],
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def resolve_git_target(path: Path) -> tuple[Path | None, str | None]:
    """把一个被检查的文件映射到「真正版本化的那份」。

    ~/.hermes/skills 是部署副本（不在 git 里），真源是 ~/dotfiles/skills。
    不做这个映射的话，「陈旧未提交」规则永远不触发（git log 在非仓库里返回 None）。
    """
    try:
        p = path.resolve()
    except OSError:
        p = path
    try:
        if HERMES_SKILLS.is_dir() and p.is_relative_to(HERMES_SKILLS):
            rel = p.relative_to(HERMES_SKILLS)
            if is_git_repo(DOTFILES_SKILLS):
                return DOTFILES_SKILLS, str(Path("skills") / rel)
            cand = DOTFILES_SKILLS / rel
            if cand.exists():
                return cand.parent, cand.name
            return None, None
    except (ValueError, OSError):
        pass
    # 已经在 dotfiles 里
    try:
        if DOTFILES_SKILLS.is_dir() and p.is_relative_to(DOTFILES_SKILLS):
            repo = p
            for _ in range(4):
                if is_git_repo(repo):
                    return repo, str(p.relative_to(repo))
                if repo.parent == repo:
                    break
                repo = repo.parent
    except (ValueError, OSError):
        pass
    return None, None


def git_last_commit(path: Path) -> str | None:
    repo, rel = resolve_git_target(path)
    if not repo or not rel:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%cI", "--", rel],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def build_ctx(rel: str, abs_file: Path, raw: str) -> FileCtx:
    lines = raw.splitlines()
    abs_paths = set()
    for m in ABS_PATH_RE.finditer(raw):
        abs_paths.add(m.group(0).rstrip("/"))
    cd_bases = []
    for i, ln in enumerate(lines):
        for m in CD_RE.finditer(ln):
            base = m.group(1).strip("`'\"")
            if base.startswith(("~", "/")):
                cd_bases.append((i, os.path.expanduser(base)))
    return FileCtx(rel, abs_file, lines, abs_paths, cd_bases)


def ctx_cd_base(ctx: FileCtx, lineno: int) -> list[str]:
    """本行或**前 3 行内**出现过的 `cd <path>` —— 命令的相对路径要相对它解析。"""
    out = []
    for i, base in ctx.cd_bases:
        if 0 <= lineno - 1 - i <= 3:
            out.append(base)
    return out


# ── 各条规则 ──────────────────────────────────────────────────────────
def check_dead_path(tok: str, ctx: FileCtx, root: Path, lineno: int, add) -> None:
    if not is_code_path(tok):
        return
    cands = resolve_candidates(tok, ctx.abs_file, root)
    # 命令行里 `cd` 过的目录也是合法解析位置
    for base in ctx_cd_base(ctx, lineno):
        cands.append(Path(base) / tok.lstrip("./"))
    if any(c.exists() for c in cands):
        return
    is_dir_ref = tok.endswith("/")
    # 父目录还在 → 一定是重命名/删除导致的陈旧引用
    for c in cands:
        parent = c.parent
        if parent.is_dir():
            if is_dir_ref:
                add(Finding("dead-path", "warning", ctx.rel, lineno,
                            "引用的目录不存在（可能是已删除的组件/缓存目录）",
                            f"{tok}   ←   {parent} 还在"))
            else:
                add(Finding("dead-path", "error", ctx.rel, lineno,
                            "路径不存在（父目录仍在，多半是被重命名或删除了）",
                            f"{tok}   ←   {parent} 还在"))
            return
    # 父目录也不在 → 可能是别的机器/示例/输出路径（warning）
    add(Finding("dead-path", "warning", ctx.rel, lineno,
                "路径不存在（父目录也不在，可能来自另一台机器或示例）", tok))


def check_dead_command(tok: str, ctx: FileCtx, root: Path, lineno: int, add) -> None:
    raw = tok.strip().strip("`'\"")
    m = re.match(r"^(python3?|bash|sh|node|npx|uv\s+run|poetry\s+run)\s+(\S+)", raw, re.I)
    if not m:
        return
    arg = m.group(2)
    if PLACEHOLDER.search(arg) or arg.startswith("$") or arg.startswith("-"):
        return
    if not re.search(r"\.(py|sh|js|ts|mjs|rb|pl)$", arg):
        return
    # 相对路径要相对「本行/前 3 行 cd 过的目录」和「文档里出现过的绝对路径」解析。
    # 真实事故形态：`cd <npm-global>/<pkg> && node dist/index.js` —— dist/index.js
    # 在 skill 目录里当然不存在，但它在**包安装目录**里存在。
    bases = ctx_cd_base(ctx, lineno)
    cands = resolve_candidates(arg, ctx.abs_file, root)
    for base in bases:
        cands.append(Path(base) / arg.lstrip("./"))
    if any(c.exists() for c in cands):
        return
    # 文档里出现过「以该相对路径结尾」的绝对路径 → 说明作者知道它在别处
    tail = arg.lstrip("./")
    for ap in ctx.abs_paths:
        if ap.endswith("/" + tail):
            return
    line = ctx.lines[lineno - 1] if lineno - 1 < len(ctx.lines) else ""
    # 文档用 `cd <dir>` 确立了工作目录，但该目录在本机不存在 → **无法验证**，
    # 不能报 error（会教 agent 跳过真问题）。降级成 warning。
    if bases and not arg.startswith(("/", "~")):
        add(Finding("dead-command", "warning", ctx.rel, lineno,
                    "命令引用的脚本无法验证（文档指定的 cd 目录在本机不存在）",
                    f"{m.group(1)} {arg}  ←  cd {' / '.join(bases)}"))
        return
    sev = "info" if DOC_DEPRECATED.search(line) else "error"
    rule = "deprecated-cmd" if sev == "info" else "dead-command"
    msg = ("命令引用的脚本不存在（文档已注明这是废弃写法）" if sev == "info"
           else "命令引用的脚本不存在（agent 照做必然失败）")
    add(Finding(rule, sev, ctx.rel, lineno, msg, f"{m.group(1)} {arg}"))


def check_dead_npm_script(line: str, ctx: FileCtx, root: Path, lineno: int, add) -> None:
    """只有 `npm run X` 和 `npm test|start|stop|restart` 才需要比对 package.json。

    之前把 `npm i -g pkg`、`pnpm --filter pkg test`、`pnpm workspaces`、
    徽章 URL `img.shields.io/npm/v/...` 全判成「脚本不存在」—— 28 条里 18 条是误报。
    """
    for m in re.finditer(r"\b(npm|pnpm|yarn|bun)\s+(?:(run)\s+)?([a-zA-Z0-9:._-]+)", line):
        runner, run_kw, script = m.group(1).lower(), m.group(2), m.group(3)
        # URL 片段（/npm/v/...）不是命令
        prefix = line[:m.start(3)].rstrip()
        if prefix.endswith("/") or prefix.endswith("://"):
            continue
        if script.startswith("-"):
            continue
        if script in PKG_MGR_BUILTINS:
            continue
        if not run_kw:
            if runner == "bun":
                continue  # bun test 是 bun 自带 runner，不是 package.json script
            if script not in PKG_MGR_SCRIPT_ALIASES:
                continue
        d = ctx.abs_file.parent
        found = None
        for _ in range(4):
            pj = d / "package.json"
            if pj.exists():
                found = pj
                break
            if d.parent == d:
                break
            d = d.parent
        if found is None:
            return
        try:
            data = json.loads(found.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            return  # 损坏的 package.json → 不判定（崩掉 ≠ 有问题）
        scripts = data.get("scripts") or {}
        if isinstance(scripts, dict) and script not in scripts:
            add(Finding("dead-npm-script", "error", ctx.rel, lineno,
                        f"`{runner} run {script}` 在 {found.name} 里没有定义",
                        f"已定义: {', '.join(sorted(scripts)[:12]) or '(无)'}"))


def check_secret(text: str, full_text: str, ctx: FileCtx, lineno: int, add) -> None:
    for pat, label in SECRET_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        snippet = m.group(0)
        # 占位符/示例值不是泄露（`sk-xxx`、`«redacted:AKIA…»`、`<your-key>`）
        if PLACEHOLDER_SECRET.search(snippet):
            continue
        if label == "private key header":
            # 只有 PEM 头、没有密钥体 → 文档在讲格式，不是在泄露密钥
            if not PRIVATE_KEY_BODY.search(full_text):
                continue
        masked = (snippet[:6] + "…" + snippet[-2:]) if len(snippet) > 10 else "…"
        add(Finding("secret-like", "error", ctx.rel, lineno,
                    f"疑似硬编码凭据：{label}", masked))
        return


def check_budget(lines: list[str], raw: str, rel: str, add) -> None:
    size = len(raw.encode("utf-8", errors="replace"))
    if size > CODEX_BYTE_CAP:
        add(Finding("budget-32k", "error", rel, 1,
                    f"文件 {size} 字节 > Codex 32 KiB 上限，超出部分会被**静默截断**",
                    f"超出 {size - CODEX_BYTE_CAP} 字节"))
    n = len(lines)
    if n > CLAUDE_LINE_CAP:
        add(Finding("budget-lines", "warning", rel, 1,
                    f"{n} 行 > 经验上限 {CLAUDE_LINE_CAP} 行，超长指令文件收益递减",
                    "按 arXiv:2607.27250 的 SELECTIVE 策略应拆成按需检索的分册"))


def check_todo(rel: str, raw: str, add) -> None:
    for i, line in enumerate(raw.splitlines(), 1):
        if re.search(r"\b(TODO|FIXME|XXX|HACK)\b[:：]?", line):
            add(Finding("todo-rot", "warning", rel, i,
                        "指令文件里的 TODO/FIXME 会被 agent 当成待办执行",
                        line.strip()[:120]))


def check_hardcoded_home(rel: str, raw: str, add) -> None:
    for i, line in enumerate(raw.splitlines(), 1):
        # 一行里可能有多个硬编码路径 → 逐个报，不要只报第一个
        for m in HARD_HOME.finditer(line):
            add(Finding("hardcoded-home", "warning", rel, i,
                        "硬编码家目录路径，换机器/换用户就失效", m.group(0)))


def check_sprawl(rel: str, lines: list[str], siblings: list[tuple[str, list[str]]], add) -> None:
    mine = set(lines)
    if len(mine) < 8:
        return
    for other_rel, other_lines in siblings:
        if other_rel == rel:
            continue
        theirs = set(other_lines)
        if len(theirs) < 8:
            continue
        union = mine | theirs
        if not union:
            continue
        j = len(mine & theirs) / len(union)
        if j >= 0.70:
            add(Finding("sprawl-duplicate", "warning", rel, 1,
                        f"与同目录 {other_rel} 内容重合度 {j:.0%}（指令副本腐烂风险）",
                        "保留单一真源 + 薄 shim，不要复制内容"))


def check_precedence_guard(rel: str, raw: str, add) -> None:
    """用户级指令文件必须声明「文档与代码冲突时以代码为准」。

    arXiv:2610.30571 实测 320 次运行：没有这句时 90.1% 的 agent 选择照抄
    陈旧文档（Claude Code 还会一边指出冲突一边照抄）；加上这句后跟代码的比例
    从 4.2% 升到 91.4%，测试通过率 89.4% → 100%。
    机制：指令文件以 instruction 身份进模型，代码只以 tool output 身份进模型，
    模型被训练成「指令 > 工具输出」。所以光保证文档正确不够，还得声明优先级。
    """
    name = Path(rel).name
    if name not in PRECEDENCE_SCOPE:
        return
    if PRECEDENCE_GUARD.search(raw):
        return
    add(Finding("no-precedence-guard", "warning", rel, 1,
                "用户级指令文件缺少「文档与代码冲突时以现有代码为准」的优先级声明",
                "arXiv:2610.30571：加上这句可把「跟代码走」从 4.2% 提到 91.4%"))


def check_stale(rel: str, abs_path: Path, add, days: int) -> None:
    if not days:
        return
    ts = git_last_commit(abs_path)
    if not ts:
        return
    try:
        from datetime import datetime, timezone
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).days
    except (ValueError, TypeError):
        return
    if age >= days:
        add(Finding("stale-uncommitted", "info", rel, 1,
                    f"文件已 {age} 天没被提交更新（指令文件腐烂的高危信号）", ts))


# ── 主流程 ────────────────────────────────────────────────────────────
def iter_markdown(root: Path):
    """遍历要检查的 markdown。

    跳过归档目录（.archive/.curator_backups 等）—— 归档技能不再注入上下文，
    里面的陈旧路径对 agent 没有影响，检查它只是噪声。
    """
    skip_dirs = {".git", "__pycache__", ".archive", ".curator_backups", ".hub"}
    for p in sorted(root.rglob("*.md")):
        if any(part in skip_dirs for part in p.parts):
            continue
        yield p


def lint(root: Path, only_rule: str | None = None, stale_days: int = 90) -> list[Finding]:
    findings: list[Finding] = []
    files = list(iter_markdown(root))

    lines_map: dict[str, list[str]] = {}
    for p in files:
        lines_map[str(p.relative_to(root))] = norm_lines(p)

    by_dir: dict[str, list[tuple[str, list[str]]]] = {}
    for rel, ls in lines_map.items():
        by_dir.setdefault(str(Path(rel).parent), []).append((rel, ls))

    for p in files:
        rel = str(p.relative_to(root))
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            findings.append(Finding("dead-path", "error", rel, 1, f"无法读取：{e}", ""))
            continue
        lines = lines_map[rel]
        ctx = build_ctx(rel, p, raw)

        def add(fnd: Finding):
            if only_rule and fnd.rule != only_rule:
                return
            findings.append(fnd)

        check_budget(lines, raw, rel, add)
        check_todo(rel, raw, add)
        check_hardcoded_home(rel, raw, add)
        check_sprawl(rel, lines, by_dir.get(str(Path(rel).parent), []), add)
        check_stale(rel, p, add, stale_days)
        check_precedence_guard(rel, raw, add)

        for i, line in enumerate(raw.splitlines(), 1):
            check_secret(line, raw, ctx, i, add)
            check_dead_npm_script(line, ctx, root, i, add)
            for m in BACKTICK.finditer(line):
                tok = m.group(1)
                check_dead_path(tok, ctx, root, i, add)
                check_dead_command(tok, ctx, root, i, add)

    findings.sort(key=lambda f: f.sort_key())
    return findings


# ── 输出 ──────────────────────────────────────────────────────────────
def render_text(findings: list[Finding], root: Path) -> str:
    out = [f"扫描根目录: {root}", ""]
    if not findings:
        out.append("✅ 没有发现问题。")
        return "\n".join(out)
    by_rule: dict[str, list[Finding]] = {}
    for f in findings:
        by_rule.setdefault(f.rule, []).append(f)
    for rule, fs in by_rule.items():
        sev = RULES.get(rule, "warning")
        out.append(f"[{sev.upper():7}] {rule}  ({len(fs)} 项)")
        for f in fs:
            out.append(f"   {f.path}:{f.line}  {f.message}")
            if f.detail:
                out.append(f"              └ {f.detail}")
        out.append("")
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    out.append("汇总: " + "  ".join(
        f"{k}={v}" for k, v in sorted(counts.items(), key=lambda kv: SEV_ORDER.get(kv[0], 9))))
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="上下文文件确定性 lint")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="扫描根目录（默认 ~/.hermes/skills）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--rule", help="只跑某条规则")
    ap.add_argument("--min-severity", choices=["error", "warning", "info"], default="info")
    ap.add_argument("--stale-days", type=int, default=90, help="多少天没提交算陈旧（0=关闭）")
    args = ap.parse_args(argv)

    root = Path(expand(args.root)).resolve()
    if not root.is_dir():
        print(f"根目录不存在: {root}", file=sys.stderr)
        return 2

    findings = lint(root, only_rule=args.rule, stale_days=args.stale_days)
    cutoff = SEV_ORDER.get(args.min_severity, 2)
    findings = [f for f in findings if SEV_ORDER.get(f.severity, 9) <= cutoff]

    if args.json:
        print(json.dumps({
            "root": str(root),
            "findings": [asdict(f) for f in findings],
            "summary": {s: sum(1 for f in findings if f.severity == s)
                        for s in ("error", "warning", "info")},
        }, ensure_ascii=False, indent=2))
    else:
        print(render_text(findings, root))

    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
