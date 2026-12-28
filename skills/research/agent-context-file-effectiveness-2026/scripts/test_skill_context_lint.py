#!/usr/bin/env python3
"""skill_context_lint 负控测试。

规则（来自本机既有教训）：
  审计器是判定器。判错会给出「看起来很权威的错误结论」。
  「崩掉的审计器」和「没发现问题」必须能区分。
  所以每条规则都要有：正控（真问题必须报出来）+ 负控（正常内容必须**不**报）。

跑：python3 test_skill_context_lint.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINTER = HERE / "skill_context_lint.py"

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def report(ok: bool, label: str, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILURES.append(label)
        print(f"  FAIL  {label}  {detail}")


def make_tree(files: dict[str, str]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="ctxlint-"))
    for rel, content in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def run_lint(root: Path, *args) -> tuple[int, str, list[dict]]:
    cmd = [sys.executable, str(LINTER), "--root", str(root), "--json", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode not in (0, 1):
        return r.returncode, r.stderr, []
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return r.returncode, f"BAD JSON: {r.stdout[:200]}", []
    return r.returncode, r.stderr, data.get("findings", [])


def rules_of(findings: list[dict]) -> set[str]:
    return {f["rule"] for f in findings}


# ─────────────────────────────────────────────────────────────────────
print("\n[1] dead-path: 正控 —— 真死路径必须报")
# 父目录仍在 → error（重命名/删除）；父目录也不在 → warning（他机/示例路径）。
root = make_tree({
    "skills/a/SKILL.md": "运行 `python3 scripts/gone.py` 和 `skills/a/scripts/vanished.py`\n",
    "skills/a/scripts/keep.py": "print(1)\n",
})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(rc == 1, "死路径 → 退出码 1", f"rc={rc} err={err[:120]}")
report("dead-path" in rules_of(f), "死路径被检出", str(rules_of(f)))

# 命令形态（`python3 scripts/gone.py`）走的是 dead-command 规则，
# 路径形态走 dead-path 规则 —— 两者都是 error。
rc2, _, f2 = run_lint(root, "--rule", "dead-command")
report("dead-command" in rules_of(f2), "死命令被检出", str(rules_of(f2)))
report(rc2 == 1, "死命令 → 退出码 1", f"rc={rc2}")

print("\n[2] dead-path: 负控 —— 活路径必须**不**报（误报就是噪声）")
root = make_tree({
    "skills/a/SKILL.md": "读 `skills/a/scripts/keep.py`，也看 `README.md`\n",
    "skills/a/scripts/keep.py": "print(1)\n",
    "skills/a/README.md": "hi\n",
})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(rc == 0, "活路径 → 退出码 0", f"rc={rc}")
report(not f, "活路径零误报", str(f))

print("\n[3] 占位符 / 模板 / 路由 不该被判死路径")
root = make_tree({
    "skills/a/SKILL.md": (
        "路径含 `YYYY-MM-DD.md` 和 `<name>` 和 `{id}` 和 `*`\n"
        "还有 API 路由 `/api/v1/users` 和 `$HOME/x` 和 `https://example.com/a.md`\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(not f, "占位符/路由/URL/环境变量零误报", str(f))

print("\n[4] 父目录还在 → error；父目录也不在 → warning（不能一刀切）")
root = make_tree({
    "skills/a/SKILL.md": "见 `skills/a/scripts/moved.py`（父在）\n",
    "skills/a/scripts/keep.py": "print(1)\n",
})
rc, err, f = run_lint(root, "--rule", "dead-path")
sev = {x["severity"] for x in f}
report(sev == {"error"}, "父目录仍在 → error", str(f))

root = make_tree({"skills/a/SKILL.md": "见 `/opt/other/machine/thing.py`\n"})
rc, err, f = run_lint(root, "--rule", "dead-path")
sev = {x["severity"] for x in f}
report(sev == {"warning"}, "他机路径 → warning", str(f))

print("\n[5] 硬编码家目录 → warning（不是 error：换机器才坏）")
root = make_tree({"skills/a/SKILL.md": "日志在 `/home/saber/x.log` 和 `C:\\tmp\\y`\n"})
rc, err, f = run_lint(root, "--rule", "hardcoded-home")
report(len(f) >= 2, "硬编码家目录被检出", str(f))

print("\n[6] 密钥检出但**不回显明文**")
SECRET = "sk-" + "A" * 40
root = make_tree({"skills/a/SKILL.md": f"我的key是 `{SECRET}`\n"})
rc, err, f = run_lint(root, "--rule", "secret-like")
report("secret-like" in rules_of(f), "密钥被检出", str(rules_of(f)))
blob = json.dumps(f, ensure_ascii=False)
report(SECRET not in blob, "密钥明文未出现在输出里", blob[:200])

print("\n[7] dead-npm-script: package.json 里没有的脚本必须报")
root = make_tree({
    "skills/a/SKILL.md": "先跑 `pnpm run build` 和 `npm run test`\n",
    "skills/a/package.json": json.dumps({"scripts": {"test": "jest"}}),
})
rc, err, f = run_lint(root, "--rule", "dead-npm-script")
msgs = [x["message"] for x in f]
report(any("build" in m for m in msgs), "缺失的 build 脚本被检出", str(msgs))
report(not any("test" in m and "没有定义" in m for m in msgs), "存在的 test 脚本不误报", str(msgs))

print("\n[8] 损坏的 package.json 不能让审计器崩掉（崩掉≠没问题）")
root = make_tree({
    "skills/a/SKILL.md": "跑 `npm run build`\n",
    "skills/a/package.json": "{ this is not json",
})
rc, err, f = run_lint(root, "--rule", "dead-npm-script")
report(rc in (0, 1), "损坏 package.json 不崩溃", f"rc={rc} err={err[:200]}")

print("\n[9] 预算规则：超 32KiB → error；超 200 行 → warning")
big = "x" * (33 * 1024)
root = make_tree({"skills/a/SKILL.md": big + "\n"})
rc, err, f = run_lint(root, "--rule", "budget-32k")
report("budget-32k" in rules_of(f), "超 32KiB 被检出", str(rules_of(f)))

root = make_tree({"skills/a/SKILL.md": "\n".join(f"line {i}" for i in range(250)) + "\n"})
rc, err, f = run_lint(root, "--rule", "budget-lines")
report("budget-lines" in rules_of(f), "超 200 行被检出", str(rules_of(f)))

print("\n[10] sprawl：同目录雷同副本 → warning")
body = "\n".join(f"共同内容 {i}" for i in range(30))
root = make_tree({
    "skills/a/AGENTS.md": body + "\n",
    "skills/a/CLAUDE.md": body + "\n",
})
rc, err, f = run_lint(root, "--rule", "sprawl-duplicate")
report("sprawl-duplicate" in rules_of(f), "雷同副本被检出", str(rules_of(f)))

print("\n[11] 负控：内容不同的两个文件不该被判 sprawl")
root = make_tree({
    "skills/a/AGENTS.md": "\n".join(f"甲内容 {i}" for i in range(30)) + "\n",
    "skills/a/CLAUDE.md": "\n".join(f"乙内容 {i}" for i in range(30)) + "\n",
})
rc, err, f = run_lint(root, "--rule", "sprawl-duplicate")
report(not f, "不同内容零误报", str(f))

print("\n[12] TODO 规则")
root = make_tree({"skills/a/SKILL.md": "TODO: 以后加个测试\n正常行\n"})
rc, err, f = run_lint(root, "--rule", "todo-rot")
report("todo-rot" in rules_of(f), "TODO 被检出", str(rules_of(f)))

print("\n[12b] 精度负控：通用目录名 / 主机名 / 裸文件名 不是路径引用")
root = make_tree({
    "skills/a/SKILL.md": (
        "目录 `src/` 和 `dist/` 和 `node_modules/` 和 `agents/`\n"
        "站点 `creator.douyin.com/` 和 `www.example.com/`\n"
        "文件 `config.yaml` 和 `toolsets.py`（裸文件名）\n"
        "路由 `/api/v1/users` 和 `/video/`\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(not f, "通用目录/主机名/裸文件名/路由 零误报", str(f))

print("\n[12c] 精度负控：示例密钥不是泄露")
root = make_tree({
    "skills/a/SKILL.md": (
        "示例 `AKIAIOSFODNN7EXAMPLE` 和 `sk-xxxxxxxx` 和 `your-api-key-here`\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "secret-like")
report(not f, "示例密钥零误报", str(f))

print("\n[12d] 归档目录被跳过（归档技能不再注入上下文）")
root = make_tree({
    ".archive/old/SKILL.md": "见 `skills/old/gone.py`\n",
    "skills/a/SKILL.md": "正常\n",
})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(not any(".archive" in x["path"] for x in f), ".archive 不被检查", str(f))

print("\n[13] 空目录 / 空文件不能崩")
root = make_tree({"skills/a/SKILL.md": ""})
rc, err, f = run_lint(root)
report(rc in (0, 1), "空文件不崩溃", f"rc={rc} err={err[:200]}")

root = make_tree({})
rc, err, f = run_lint(root)
report(rc == 0, "空目录 → 退出码 0", f"rc={rc} err={err[:200]}")

print("\n[14] 不存在的根目录 → 退出码 2（用法错，与「干净」区分）")
r = subprocess.run([sys.executable, str(LINTER), "--root", "/nonexistent/xyz"],
                   capture_output=True, text=True, timeout=30)
report(r.returncode == 2, "坏根目录 → 退出码 2", f"rc={r.returncode}")

print("\n[15] --min-severity 过滤生效")
root = make_tree({"skills/a/SKILL.md": "见 `/opt/other/thing.py`\n"})
rc, err, f = run_lint(root, "--min-severity", "error")
report(not f, "warning 被 --min-severity error 过滤掉", str(f))
rc, err, f = run_lint(root, "--min-severity", "warning")
report(len(f) >= 1, "warning 在 --min-severity warning 下保留", str(f))

print("\n[16] 结果确定性：同输入跑两次输出完全一致")
root = make_tree({
    "skills/a/SKILL.md": "见 `~/.hermes/missing/x`\nTODO: x\n",
})
_, _, f1 = run_lint(root)
_, _, f2 = run_lint(root)
report(f1 == f2, "两次运行结果一致", f"{len(f1)} vs {len(f2)}")

print("\n[17] finding 排序稳定：severity 优先")
root = make_tree({
    "skills/a/SKILL.md": "TODO: x\n见 `/opt/other/thing.py`\n",
})
_, _, f = run_lint(root)
sev_order = [x["severity"] for x in f]
report(sev_order == sorted(sev_order, key=lambda s: {"error": 0, "warning": 1, "info": 2}[s]),
       "按 severity 排序", str(sev_order))

# ─────────────────────────────────────────────────────────────────────
print("\n[18] 负控：包管理器内建子命令不是 package.json script（2026-12-28 实测 28 条里 18 条误报）")
root = make_tree({
    "skills/a/SKILL.md": (
        "装 `npm i -g pkg`，跑 `pnpm install`，用 `npm publish`，"
        "`yarn add x`，`pnpm --filter @scope/pkg test`（flag 不是脚本名）\n"
    ),
    "skills/a/package.json": json.dumps({"scripts": {"test": "jest"}}),
})
rc, err, f = run_lint(root, "--rule", "dead-npm-script")
report(not f, "内建子命令/flag 零误报", str(f))

print("\n[18b] 负控：徽章 URL 里的 /npm/v/ 不是命令")
root = make_tree({
    "skills/a/README.md": '<img src="https://img.shields.io/npm/v/pkg.svg?color=cb3837"/>\n',
    "skills/a/package.json": json.dumps({"scripts": {"test": "jest"}}),
})
rc, err, f = run_lint(root, "--rule", "dead-npm-script")
report(not f, "徽章 URL 零误报", str(f))

print("\n[18c] 正控：`npm run build` 真不存在时必须报（别把规则改瞎了）")
root = make_tree({
    "skills/a/SKILL.md": "跑 `npm run build`\n",
    "skills/a/package.json": json.dumps({"scripts": {"test": "jest"}}),
})
rc, err, f = run_lint(root, "--rule", "dead-npm-script")
report(len(f) >= 1, "真死脚本仍被检出", str(f))

print("\n[18d] 负控：AKIA… 里带省略号 = 文档占位符，不是真 key")
root = make_tree({
    "skills/a/SKILL.md": "--access-key-id AKIAEX...3456\n",
})
rc, err, f = run_lint(root, "--rule", "secret-like")
report(not f, "AKIAEX...3456 占位符零误报", str(f))

print("\n[18e] 负控：只有 PEM 头、没有密钥体 = 在讲格式不是泄露")
root = make_tree({
    "skills/a/SKILL.md": "| Private Key | `-----BEGIN PRIVATE KEY-----` | PEM format |\n",
})
rc, err, f = run_lint(root, "--rule", "secret-like")
report(not f, "PEM 头零误报", str(f))

print("\n[18f] 正控：真 PEM（头 + base64 体）必须报")
body = "A" * 60
root = make_tree({
    "skills/a/SKILL.md": f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----\n",
})
rc, err, f = run_lint(root, "--rule", "secret-like")
report("secret-like" in rules_of(f), "真 PEM 被检出", str(rules_of(f)))

print("\n[18g] 负控：change-this/generate-a 这类占位 secret 不是泄露")
root = make_tree({
    "skills/a/SKILL.md": 'secret: "change-this-secret-in-production"\nsecret: "generate-a-strong-secret-here"\n',
})
rc, err, f = run_lint(root, "--rule", "secret-like")
report(not f, "占位 secret 零误报", str(f))

print("\n[18h] 负控：`cd <包安装目录> && node dist/index.js` —— 相对包目录，不能报 error")
root = make_tree({
    "skills/a/SKILL.md": (
        "先 `cd /home/saber/.npm-global/lib/node_modules/pkg`\n"
        "再 `node dist/index.js gateway --port 18888`\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "dead-command")
# cd 目录在本机不存在 → 无法验证 → 只能是 warning，绝不能是 error
report(not any(x["severity"] == "error" for x in f),
       "cd 之后相对包路径 不报 error", str(f))
report(all(x["severity"] in ("warning", "info") for x in f),
       "cd 之后相对包路径 只降级为 warning/info", str(f))

print("\n[18i] 负控：文档明示「废弃/已删除」的命令 → info 不是 error")
root = make_tree({
    "skills/a/SKILL.md": "- **废弃入口**：`node old_entry.mjs` — 已删除，使用会直接失败\n",
})
rc, err, f = run_lint(root)
sevs = {x["severity"] for x in f if x["rule"] in ("deprecated-cmd", "dead-command")}
report(sevs == {"info"}, "废弃命令降级为 info", str(f))

print("\n[18j] 负控：`.next/` 等构建产物目录不是死路径")
root = make_tree({"skills/a/SKILL.md": "构建产物在 `.next/` 目录\n"})
rc, err, f = run_lint(root, "--rule", "dead-path")
report(not f, "构建产物目录零误报", str(f))

print("\n[19] 优先级守卫：用户级指令文件缺「以现有代码为准」→ warning")
root = make_tree({
    "SOUL.md": "# 人格\n你是一个助手。\n",
})
rc, err, f = run_lint(root, "--rule", "no-precedence-guard")
report("no-precedence-guard" in rules_of(f), "缺优先级声明被检出", str(rules_of(f)))

print("\n[19b] 负控：已有优先级声明 → 不报")
root = make_tree({
    "SOUL.md": (
        "# 人格\n"
        "当文档与现有代码冲突时，以现有代码为准，并在回复里指出发现的不一致。\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "no-precedence-guard")
report(not f, "已有优先级声明零误报", str(f))

print("\n[19c] 负控：英文原句也算数")
root = make_tree({
    "AGENTS.md": (
        "When a repository's documentation and its existing code disagree, "
        "follow the conventions used in the existing code.\n"
    ),
})
rc, err, f = run_lint(root, "--rule", "no-precedence-guard")
report(not f, "英文原句零误报", str(f))

print("\n[19d] 负控：技能级 SKILL.md 不需要这条（不是用户级指令文件）")
root = make_tree({
    "skills/a/SKILL.md": "# 技能\n用法随便。\n",
})
rc, err, f = run_lint(root, "--rule", "no-precedence-guard")
report(not f, "SKILL.md 不误报", str(f))

print("\n" + "=" * 68)
print(f"PASS {PASS}   FAIL {FAIL}")
if FAILURES:
    print("失败项:")
    for x in FAILURES:
        print("  -", x)
    sys.exit(1)
print("all negative controls passed")
