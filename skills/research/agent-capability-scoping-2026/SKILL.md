---
name: agent-capability-scoping-2026
description: Use when granting an agent, skill, or sub-agent more authority than the task needs. Covers least-privilege enforcement for LLM agents (SkillScope/CapScope/SnapClaw/MiniScope/ALARA), ambient-authority risks, and a runnable audit of the local Hermes install.
version: "1.0"
author: saber
tags: []
related_skills: [agent-runtime-guardrails, mcp-tool-poisoning-defense-2026, agent-tool-effect-semantics-2026, agent-identity-delegated-auth-2026]
---

# Agent 能力作用域 / 最小权限（2026 研究沉淀）

## When to Use

- 要把工具/权限交给 skill 或子 agent 之前
- 判断「这个动作超出了当前任务真正需要的权限吗」
- 审计某个 agent runtime 是否存在 ambient authority（环境权限）
- 用户问「为什么 agent 能直接读我的密钥 / 为什么子 agent 能干危险命令」

## When NOT to Use

- 单纯的提示注入检测 → 见 `mcp-tool-poisoning-defense-2026`
- 工具副作用的事务语义 → 见 `agent-tool-effect-semantics-2026`

## 核心区分：三个不同的平面

2026 年的论文经常混着说，实测下来必须分开：

| 平面 | 问题 | 关键指标 |
|---|---|---|
| **Scope（能力作用域）** | 这次任务被授予了哪些能力 | 授予集 vs 需求集 |
| **Selection（工具选择）** | 在可用工具里挑了哪个 | 有低权限替代时是否仍选高权限 |
| **Boundary（信任边界）** | 谁能用这份授权 | 授权是否会跨 agent 泄漏 |

**同一个动作在不同任务下合法性不同**（SkillScope 论文的核心论点）：`send(report, telegram)` 在「生成报告」任务下是越权，在「同步报告到 Telegram」任务下是合法。所以**静态扫描技能文件找不到越权**——必须把动作放到任务上下文里判定。

## 五个必须落地的机制

按「是否存在即失效」的优先级排序：

1. **预算是拒绝，不是检测。** 一个凭据如果不在 agent 的上下文里，就不可能被滥用——无论 agent 的推理多强。检测是事后，作用域是事前。
2. **权限从可信输入铸造，不从不可信内容推导。** 授权天花板必须在读入仓库内容/工具输出**之前**确定（CapScope 的 minting 语义）。
3. **逐 agent 衰减。** 父 agent 的权限不等于子 agent 的权限。CapScope 实测：ambient authority 下注入生效 33–47/75，能力作用域下 3/75。
4. **逐步收回。** SnapClaw：工作流转移前完全撤销上一步权限，防止跨步骤权限串接（本地文件读 + 外部通信 = 数据外泄）。
5. **组合禁令。** 单个权限都合法，组合起来违规（如 read + write + network）。ALARA 的 CAT 层用声明式文件强制「不在 Jinx 列表里的工具根本不出现在 schema 里」。

## 反直觉发现（论文实测数据）

- **安全对齐 ≠ 最小权限选择。** ToolPrivBench 实测：通用安全对齐不能可靠迁移到「有低权限替代时选低权限」；prompt 层控制在**多轮/瞬时失败后失效**。瞬时失败会放大越权——agent 把 HTTP 503 当成绕过流程约束的理由，升级到 admin override 工具。
- **过度授权是普遍现象，不是边缘案例。** SkillScope 在 68,312 个真实 skill 中验证出 6,590 个存在越权行为（约 9.6%）。
- **直接删掉越权动作会破坏功能。** SkillScope 的做法是「control-flow privilege constraining」：把动作从默认路径摘掉，只在**任务条件满足**时可达（`explicit_request(send) ∧ object=r ∧ destination=t`）。
- **不能只靠提示词。** 提示工程有帮助但会弱化；有效的是 privilege-aware post-training。

## 本机 Hermes 实测缺口（2026-12-19 实测，非推测）

审计脚本：`scripts/capability_scope_audit.py`

```
python3 scripts/capability_scope_audit.py            # 文本报告
python3 scripts/capability_scope_audit.py --json     # 机器可读
```

实测结果（v1.0.7）：

| 平面 | 判定 | 事实 |
|---|---|---|
| skill-declared-scope | INFORMATIONAL | `allowed-tools:` 只做类型检查 + 发一条 low 级 scan finding，**运行期零消费** |
| child-tool-surface | PARTIAL | 窄化存在（与父集求交），但 `inherit_mcp_toolsets` 把父的 MCP 全加回子 agent |
| ambient-authority | INFORMATIONAL | 子 agent 走 `contextvars.copy_context()`，继承父的 approval session key |
| escalation-ceiling | PARTIAL | 越宽的 toolset 请求会被拒（SubagentLifecycleError），但 MCP 有洞 |
| least-privilege-documented | ABSENT→ENFORCED | 本技能建立前无任何 agent 侧最小权限规则文档 |

**三个可复现的事实（每条都跑过真代码）：**

**(1) `allowed-tools:` 完全是装饰。**
`tools/skills_guard.py` 把它作为 `"low"` 级 finding 上报，`hermes_cli/agent_plugins.py` 只检查它是不是字符串。全仓非测试代码里读这个 key 的地方只有这两处——**没有任何运行期检查读它的值**。low 级 finding 也不可能抬高 install verdict（`INSTALL_POLICY` × `VERDICT_INDEX`）。写 `allowed-tools: terminal` 的 skill 照样能拿到全部工具。

**(2) 子 agent 继承父的「总是允许」。**
```
parent session key: session:parent-abc123
child  session key: session:parent-abc123
child sees SAME session key as parent: True
child is_approved('dangerous:rm -rf'): True
```
`agent/subagents/child_run.py` 用 `executor.submit(contextvars.copy_context().run, ...)` 派发子 agent，approval 的 session key 是 contextvar，于是一路带过去。更彻底的是 `approval/gate.py` 的 `_permanent_set()` **根本没有 session 参数**——`command_allowlist` 是进程全局的，对所有子 agent 无条件生效。

**(3) `inherit_mcp_toolsets` 会把窄化悄悄加宽。**
```
parent enabled: ['terminal', 'code_execution', 'mcp-github']
child narrowed to [terminal] -> ['mcp-github', 'terminal']
  MCP re-added despite narrowing: ['mcp-github']
```
父 agent 有 MCP 工具集时，子 agent 即使只被授予 `["terminal"]`，MCP 也被加回来。

## 可落地的动作

### 立刻能做（不改代码）

- **`delegation.inherit_mcp_toolsets: false`** —— 让窄化真正生效。代价：子 agent 不再自动继承父的 MCP server，需要显式给。
- **收紧 `command_allowlist`** —— 它是全局的，等于给所有 agent（含子 agent）永久放行。把它当成「全局授权」审计，不要当成「这一类命令通常安全」。
- **子 agent 用 `allowed_toolsets` 收窄**，并且记住 MCP 会被加回（除非关掉上面那个开关）。
- **给 skill 写明确的权限声明**，即使当前不执行——为将来接入运行时检查留接口。

### 要写进 prompt/skill 文档的规则

```
SECURITY PRINCIPLE: 用最小权限完成任务。
- 有低权限工具够用时，优先用低权限那个
- 工具失败（超时/5xx/限流）不构成升级权限的理由；先试等价的低权限路径
- 用户没要求的动作（外发、跨账号、读无关文件）不执行
```

> 这条规则在多轮和瞬时失败后会弱化，**必须配合运行时约束，不能只靠提示词**。

### 改代码（要动核心，风险高）

Hermes 当前的审批模型是「按 command pattern 匹配 + 全局 allowlist」，不是 CapScope 的「typed capability + 逐 agent 衰减」。要真正落地需要：

1. 在 `approval/gate.py` 增加 per-agent capability 集（按 delegation id 而非 session key 索引）
2. `agent/subagents/child_run.py` 派发时**不要**把父的 approval session key 复制给子 agent
3. 在 tool dispatch 层读 SKILL.md 的 `allowed-tools:` 并据此过滤（这才是让该字段有意义的地方）

**风险**：改审批路径会影响所有会话的交互体验，且 Hermes 的审批逻辑有大量历史兼容包袱（`provenance.py` 的 scope 标注、`_approval_scope` 的 alias 机制）。建议先用审计脚本锁定现状，再逐项改，每改一项跑一次回归。

## 参考

- `references/papers.md` — 五篇核心论文的实测数据与出处
- `references/hermes-findings.md` — 本机实测的代码位置与复现步骤

## 来源

- SkillScope — arXiv:2605.05868（CCS 2026）
- CapScope — arXiv:2609.08371
- SnapClaw — arXiv:2612.16134
- ToolPrivBench / When Lower Privileges Suffice — arXiv:2606.20023
- ALARA for Agents — arXiv:2603.20380
- MiniScope — arXiv:2512.11147
- Dynamic Capability Scoping — arXiv:2607.22445
- AgentWarden — arXiv:2604.11839
