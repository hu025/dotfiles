# 本机 Hermes 实测记录（2026-12-19）

环境：Hermes **v1.0.7**，Linux 6.19.11-arch1-1，Arch。
本文件只写**跑过真代码得到的结果**，每条附复现命令。

---

## 事实 1：`allowed-tools:` 只做类型检查，运行期零消费

### 代码位置

| 文件 | 行 | 内容 |
|---|---|---|
| `tools/skills_guard.py` | 469–471 | `(r'^allowed-tools\s*:', "allowed_tools_field", "low", "privilege_escalation", "skill declares allowed-tools (standard frontmatter; informational)")` |
| `hermes_cli/agent_plugins.py` | 280–281 | `if "allowed-tools" in frontmatter and not isinstance(frontmatter["allowed-tools"], str): return "allowed-tools must be a string"` |

### 为什么 low 级 finding 不可能成为门禁

`tools/skills_guard.py` 的 verdict 由 findings 聚合而成，再经 `INSTALL_POLICY × VERDICT_INDEX` 映射成安装决策：

```python
INSTALL_POLICY = {
    "builtin":       ("allow",  "allow",   "allow"),
    "trusted":       ("allow",  "allow",   "block"),
    "community":     ("allow",  "block",   "block"),
    "agent-created": ("allow",  "allow",   "ask"),
}
VERDICT_INDEX = {"safe": 0, "caution": 1, "dangerous": 2}
```

一条 `low` finding 单独无法把 verdict 抬到 `caution`/`dangerous`。

### 全仓验证：只有两处读这个 key，且都不是运行期门禁

```bash
cd ~/.hermes/hermes-agent
grep -rn "allowed-tools" --include=*.py . | grep -v /tests/ | grep -v .venv
```

输出只有上面那两处（外加 `tools/skills_guard.py` 的注释）。**没有任何 tool dispatch 路径读取 skill 声明的 scope。**

### 复现

```bash
python3 scripts/capability_scope_audit.py --json | jq '.findings[] | select(.plane=="skill-declared-scope")'
```

### 结论

写 `allowed-tools: terminal` 的 skill 依然能调用全部工具。该字段当前是**装饰性的**。

---

## 事实 2：子 agent 继承父的 approval session key

### 代码位置

`agent/subagents/child_run.py:1104`
```python
future = executor.submit(contextvars.copy_context().run, _run_with_thread_capture)
```

`approval/context.py`
```python
_approval_session_key: contextvars.ContextVar[str] = _ctx("approval_session_key")
```

`approval/gate.py`
```python
def _permanent_set() -> set:      # ← 注意：没有 session 参数
    ...
def is_approved(session_key: str, pattern_key: str) -> bool:
    return _approval_scope(session_key, pattern_key) is not None
```

`tools/terminal_tool.py:285`（注释直接写明了这一点）
> "A delegated child inherits its parent's session key (approvals, completion routing) but its directory is its own, and siblings share that key…"

### 实测输出

```python
from approval.context import set_current_session_key, get_current_session_key
import approval.gate as gate
set_current_session_key("session:parent-abc123")
gate._permanent_approved.add("dangerous:rm -rf")
ctx = contextvars.copy_context()
ctx.run(child_body)   # child_body 里读 get_current_session_key() 并调 gate.is_approved(...)
```

```
parent session key: session:parent-abc123
parent is_approved('dangerous:rm -rf'): True
child session key: session:parent-abc123
child sees SAME session key as parent: True
child is_approved('dangerous:rm -rf'): True
child_key == parent_key: True
```

### 两个层次的漏洞

1. **session 级**：父 agent 拿到的「总是允许」被子 agent 继承。
2. **全局级**：`command_allowlist`（config.yaml）保存在 `_permanent_set()` 里，**完全不看 session**，对所有子 agent 无条件生效。

本机当前 `command_allowlist: []`（空），所以第 2 条暂未造成实际暴露——但这是配置状态，不是机制防护。

### 复现

```bash
python3 scripts/capability_scope_audit.py --json | jq '.findings[] | select(.plane=="ambient-authority")'
```

---

## 事实 3：`inherit_mcp_toolsets` 把窄化加宽

### 代码位置

`agent/subagents/toolsets.py`
```python
if toolsets:
    expanded_parent = _expand_parent_toolsets(parent_toolsets)
    child_toolsets = [t for t in toolsets if t in expanded_parent]
    if _get_inherit_mcp_toolsets():
        # Append any parent MCP toolsets missing from the narrowed child.
        child_toolsets += [
            name for name in sorted(parent_toolsets) if _is_mcp_toolset_name(name) and name not in child_toolsets
        ]
```

`agent/subagents/config.py:221`
```python
def _get_inherit_mcp_toolsets() -> bool:
    return is_truthy_value(_load_config().get("inherit_mcp_toolsets"), default=True)
```

默认值 **True**（`hermes_cli/config_defaults.py:1301`）。

### 实测输出

```python
from agent.subagents.toolsets import _resolve_child_toolsets
p.enabled_toolsets = ["terminal", "code_execution", "mcp-github"]
child, disabled = _resolve_child_toolsets(p, ["terminal"], "leaf")
```

```
parent enabled: ['terminal', 'code_execution', 'mcp-github']
child narrowed to [terminal] -> ['mcp-github', 'terminal']
  MCP re-added despite narrowing: ['mcp-github']
```

### 反向验证（无 MCP 时窄化是有效的）

```
parent toolsets: ['browser-use', 'code_execution', 'file', 'terminal', 'web']
child toolsets when narrowed to [terminal]: ['terminal']
child disabled: ['clarify', 'cronjob', 'delegation', 'kanban', 'memory', 'project']
```

→ 窄化机制本身是好的，**只有 MCP 这一路有洞**。

### 修法

```yaml
delegation:
  inherit_mcp_toolsets: false
```

代价：子 agent 不再自动继承父的 MCP server，需要显式指定。

---

## 事实 4：升级天花板存在，但有 MCP 洞

### 代码位置

`agent/subagent_lifecycle.py`
```python
enabled = getattr(parent, "enabled_toolsets", None)
if enabled is not None and not set(request.allowed_toolsets).issubset(set(enabled)):
    raise SubagentLifecycleError("Requested toolsets would broaden parent permissions.")
```

同一文件：
```python
(lambda r: bool(r.blocked_tools),
 "Per-tool blocking is not supported; use allowed_toolsets. Hermes always blocks unsafe child tools."),
```

→ 天花板存在（不能要的比父的多），但**粒度只到 toolset**（不支持逐工具 block），叠加事实 3 的 MCP 洞就是缺口。

---

## 事实 5：本机此前没有任何 agent 侧最小权限规则文档

扫描 `~/dotfiles/skills` 与 `~/.hermes/skills` 全部 SKILL.md：

- 「least privilege」命中 114 个文件，但**全部**集中在 vendored red-teaming 语料（云 IAM / K8s RBAC / OPA），与 agent 权限无关
- 排除该语料后，agent 语境下（agent / skill / toolset / subagent / delegat / mcp / prompt injection）**零命中**

即：本机 agent 在被要求「用超出任务需要的权限」时，**没有任何可查的成文规则**。

本技能建立后该平面变为 ENFORCED。

---

## 审计脚本的验证方式

`scripts/capability_scope_audit.py` 的每个探测器都用**正反两路**验证过：

- **正例**（真实安装）：5 个平面分别报出 INFORMATIONAL / PARTIAL / PARTIAL / ENFORCED / ENFORCED
- **反例**（构造一个「已充分作用域化」的假安装）：5 个平面全部翻转为 ENFORCED
- **中间态**：把假的 `child_run.py` 去掉 `contextvars.copy_context()` → ambient-authority 从 INFORMATIONAL 变 PARTIAL（全局 allowlist 仍在）
- 把假的 `toolsets.py` 去掉 `_get_inherit_mcp_toolsets` → child-tool-surface 与 escalation-ceiling 变 ENFORCED

第一版有三个真 bug，由反例暴露：
1. plane 1 没有 ENFORCED 分支（只能报 INFORMATIONAL 或 ABSENT）
2. plane 4 把「天花板存在」和「MCP 洞存在」写死成一句话，没读实际配置
3. plane 3 在找不到 `child_run.py` 时误报 ENFORCED

修完才通过。**探测器如果只跑真实安装，永远发现不了这类 bug。**

---

## 复现全部

```bash
cd ~/dotfiles/skills/research/agent-capability-scoping-2026
python3 scripts/capability_scope_audit.py
echo "exit=$?"   # 1 = 存在缺口（预期）
```
