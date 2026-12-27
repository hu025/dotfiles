---
name: agent-delegation-cost-2026
description: Use when deciding whether to delegate to a subagent, when a delegation bill looks wrong, or when you need the real per-spawn token cost of a child agent. Covers resident boot context, skills-index carry-over, Anthropic 15x multi-agent multiplier, and a runnable read-only auditor for Hermes state.db.
triggers: [delegation cost, 委派成本, 子代理成本, subagent cost, spawn cost, spawn overhead, delegation overhead, 多智能体成本, multi-agent cost, token multiplier, 15x tokens, resident context, 常驻上下文, boot sequence, 启动开销, skills index cost, 技能索引成本, delegate_task 成本, 派子agent值不值, 委派值不值, orphan agent, 孤儿上下文]
owner: hermes-evolution
created: 2026-12-27
updated: 2026-12-27
tags: [delegation, subagent, cost-attribution, resident-context, skills-index, token-cost, multi-agent, orchestration]
related_work: skills/research/agent-delegation-contract-2026 (委派的输入侧契约) / skills/research/agent-finops (成本归因与摊销) / skills/research/agent-context-compression-policy (压什么何时压) / skills/research/agent-capability-exposure-2026 (该让模型看见哪些技能) / skills/research/agent-parallel-tool-economics-2026 (工具调用经济学) / skills/research/agent-prompt-cache-geometry (缓存几何与写入支出) / skills/agent-orchestration (编排模式总览)
---

# Agent Delegation Cost (2026)

## 核心论点

**每个子 agent 都要重新付一遍常驻上下文（resident context），而这笔钱不在子 agent 的"工作"里。**

Anthropic 自己的口径：单个 agent ≈ chat 的 **4×** token，多 agent 编排 ≈ chat 的 **15×** token。
这 15× 不是"子 agent 多干了活"，而是**编排器 + 每个子 agent 各自完整发送一遍系统提示和工具 schema**。

本机实测（2026-12-27，Hermes v1.1.0，39 个真实 subagent session）：

| 项 | 数值 |
|---|---|
| 子 agent 的 cache_read 占其全部 token | **91.17%** |
| 每个子 agent 每轮的 cache_read 中位数 | **44,752 token** |
| 子 agent 实际调用 skill 的比例 | **1.16%**（skill_view 6 + skill_manage 3 / 全部 774 次调用） |
| 子 agent 继承的常驻上下文 | **42,286 token/轮**（其中技能索引 30,634） |
| 去掉 skills 工具集后的常驻上下文 | **10,486 token/轮** |
| **省下** | **31,800 token/轮 = 启动开销的 75.2%** |

> **最扎眼的一条**：每个子 agent 每轮背着 **30,634 token 的技能索引**，
> 而它真正用到技能的概率是 **1.16%**。这是纯亏损。

## 三个成本来源（别混着算）

| 来源 | 是什么 | 谁付 | 能不能避免 |
|---|---|---|---|
| **常驻上下文** | 系统提示 + 工具 schema + 技能索引 | 每个 spawn 一次，之后每轮都在 | **能**（缩工具集、去掉 skills） |
| **上下文重复** | 编排器和每个子 agent 各自发一遍同样的静态内容 | × 子 agent 数 | 能（用指针/黑板，不中继全文） |
| **轮次累积** | 每轮重发全部历史，成本 ~ O(轮次²) | 单 agent 也有 | 部分（压缩/截断） |

Hermes 的 `delegate_task` 走的是**消息传递基质**（不是共享状态），
所以第 2 类成本天然存在 —— 详见 `skills/research/agent-orchestration/blackboard-shared-state`。

## 本机实测细节（2026-12-27）

### 1. 常驻上下文构成（`scripts/delegation_cost_audit.py`）

| 子 agent 形态 | 工具数 | 技能索引 | 工具 schema | **常驻 token/轮** |
|---|---|---|---|---|
| 继承父全部（含 skills） | 25 | 30,634 | 11,442 | **42,286** |
| 继承父但去掉 skills | 22 | 0 | 10,276 | **10,486** |
| 最小集（terminal/file/web） | 8 | 0 | 2,704 | **2,914** |

→ 顺序成立：最小 < 去skills < 全量。**去掉 skills 是唯一"免费"的杠杆**
（不损失能力，只是子 agent 不会去查技能）。

### 2. 真实子 agent 用了什么工具（修正后）

```
execute_code 210 | terminal 210 | read_file 98 | web_search 69 | patch 63
write_file 47 | search_files 30 | todo 26 | web_extract 9
skill_view 6 | skill_manage 3 | process 3
```

子 agent 的主力是 `execute_code`/`terminal`（各 210），**技能几乎不被用**。

### 3. 决策规则（本机口径）

> **派子 agent 的理由只有三个**：① 子任务互相独立可并行；
> ② 主 agent 上下文确实装不下了（实测质量损失，不是"保险起见"）；
> ③ 子任务需要的工具明显少于主 agent。
>
> **"为了保护上下文"不算理由** —— 除非主 agent 上下文真的快满了。
> 本机 cache_read/轮中位数 44,752 token，1M 上下文的主模型撑得住。
>
> **强制委派是反模式**：Anthropic 实测强制把事实查找派给专家，
> 每工单成本从 1.63¢ 涨到 2.52¢（**+55%**），质量没变好。

### 4. 何时值得派

| 情况 | 值得？ |
|---|---|
| 10+ 个独立子任务并行 | **值得**（墙钟收益 > token 代价） |
| 子任务需要少得多的工具集 | **值得**（常驻上下文可降 4-14×） |
| 主 agent 上下文已 >70% 满 | **值得** |
| 只是"想让答案更好" | **不值得**（+55% 成本） |
| 子任务串行依赖 | **不值得**（协调开销吃掉收益） |
| 只是想让子 agent 少用工具 | **不值得**（直接给工具集更省） |

## 落地：本机可直接做的三件事

1. **给子 agent 去掉 skills 工具集**（`delegation.inherit_mcp_toolsets` 之类，
   但 skills 是内置 toolset —— 需要在派发时显式收窄）。
   本机每轮省 **31,800 token**，占子 agent 启动开销 **75.2%**，
   而实际技能使用率只有 1.16%。
2. **给子 agent 窄工具集**：从 25 个降到 8 个，常驻上下文从 42,286 → 2,914（**-93%**）。
3. **回传结果用指针不用全文**：子 agent 写文件、只回传路径 + 结论，
   避免全文经编排器中继再付一次。

## 审计脚本

```bash
# 用 Hermes 自己的 venv（裸 python3 可能 import 不到 runtime）
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-delegation-cost-2026/scripts/delegation_cost_audit.py \
  [--db ~/.hermes/state.db] [--json out.json]

# 自检（正反两路 + 回归用例）
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-delegation-cost-2026/scripts/selftest_delegation_cost.py
```

只读，不改任何状态。

## ⚠ 本技能在审计时抓到的真实 bug（2026-12-27）

`db_children()` 的每工具归因查询原本写成：

```sql
SELECT tool_name, COUNT(*) FROM messages WHERE session_id=? AND tool_name IS NOT NULL
```

**没有 `GROUP BY`。** SQLite 在这种写法下返回**任意一行**的 `tool_name`
配上该 session 的**总行数**，于是把每个工具的次数全部伪造了：

| 工具 | 错误值（无 GROUP BY） | 真实值（有 GROUP BY） |
|---|---|---|
| read_file | 218 | **98** |
| terminal | 78 | **210** |
| execute_code | 179 | **210** |
| todo | 175 | **26** |
| web_search | 118 | **69** |

总行数对得上（774），但**归因完全错** —— 结论会直接反过来：
原报告说"子 agent 主要在 read_file"，真实是 terminal/execute_code 才是主力。

> **通用教训**：`SELECT k, COUNT(*)` 后面漏掉 `GROUP BY k`，SQLite **不报错**，
> 静默返回一个任意行的值。SQLite 的宽松让这个 bug 逃过了所有正向测试。
> 唯一能抓住它的办法是**构造含多个不同值的合成数据**并断言"不同 key 必须分开计数"。

本技能的自检现在含一个专门的回归用例（T6 REGRESSION），
把 `GROUP BY` 去掉会立刻失败（已用负控实测：`{'read_file': 4}` → exit 1）。

**同款模式在本机多处出现，值得全局排查**：任何 `SELECT <col>, COUNT(*) ...`
不带 `GROUP BY <col>` 的地方都有这个缺陷。

## 来源

- Anthropic, "How we built our multi-agent research system"（2025-06-13）——
  4× / 15× token 倍数；BrowseComp 上 token 消耗解释 80% 的性能方差
- https://www.agentic-patterns.com/patterns/sub-agent-spawning（2026-12-10 更新）——
  强制委派 +55% 成本（1.63¢→2.52¢）；2-4 个子 agent 上限；反信号清单
- https://getnadir.com/blog/multi-agent-orchestration-15x-token-cost/（2026-07-04，
  2026-11-02 更正）—— 三类额外成本（重复静态上下文 / 全量交接 / 固定 spawn 开销）；
  Anthropic 自己的多 agent 文档说不会按角色路由子 agent
- https://arxiv.org/abs/2611.33098（Delegent, 2026-11-24）—— 把简单子任务交给
  27B SLM 可降前沿模型 67%（长程编码）/59%（agentic 搜索），性能无损
- https://arxiv.org/abs/2606.05670（Do More Agents Help?）—— LLM-Debate/ChatEval
  token 用量是 Core 的 1.39×/4.34×，但 pooled accuracy 更低
- https://arxiv.org/abs/2607.06906（Harness Effect）—— 编排设计本身降 38% token
  强度、41% 成本；sub-agent 委派在弱模型上不可靠（fast tier 仅 0.42-0.45）
