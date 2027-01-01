---
name: agent-budget-conservation-2026
description: Use when auditing or designing resource budgets, token/cost caps, deadlines, or timeouts for agents and multi-agent delegation. Trigger: "budget conservation", "child token budget", "delegation deadline", "subagent timeout semantics", "child budget propagation", "resource contract", "reserve buffer", "budget overrun", "parent cap exceeded by children", "inactivity vs wall-clock timeout".
version: "1.0"
author: saber
tags: [research, agents, budgets, multi-agent, resource-governance, reliability]
related_skills: [agent-finops, agent-eval-cost-budget-2026, agent-engineering/agent-scheduling-reliability, research/agent-clock-skew-2026, research/agent-delegation-contract-2026, research/agent-termination-gate-2026, research/agent-failover-capability-parity-2026]
---

# Agent 预算守恒与截止期传播层 (Budget Conservation & Deadline Propagation)

## When to Use

- 设计或审计 **父agent → 子agent** 的资源边界（token / 花费 / 轮次 / 时间）。
- 出现「子agent跑飞」「父agent的预算被子agent吃光」「超时了但任务还在跑」这类症状。
- 需要判断某个 timeout 到底是**挂钟上限**还是**无活动上限**。
- 讨论「预算怎么分给多个子agent」「一个子agent超支了兄弟怎么办」。

## When NOT to Use

- 只是**成本报表 / 归因**（谁花了多少）→ 用 `agent-finops`（那是归因，不是守恒）。
- 只是**token压缩 / 上下文节省** → 用 `agent-context-compression-policy`。
- 只是**重试退避 / 幂等键** → 用 `agent-engineering/agent-scheduling-reliability`。
- 只是**时钟来源**（单调钟 vs 壁钟）→ 用 `agent-clock-skew-2026`（那是取时间的正确性，本技能是**预算的传播**）。

## 核心命题（三条）

> **1. 资源边界必须随任务一起传播。**
> 父agent划给自己的预算，若不显式分给子agent，子agent就用**自己的独立上限**跑。
> 「父的cap是75轮、子的是75轮」意味着最坏情况 **150轮**，不是75轮。

> **2. 预算是守恒的，不是继承的。**
> 守恒律：`Σ(子agent的分配) ≤ 父agent的预算 − 预留`。
> 缺的不是「记账」，是**分配前**的那一步（预留 + 上限 + 回收）。

> **3. 「超时」这个词有歧义，必须区分两种语义。**
> - **挂钟上限（wall-clock cap）**：从dispatch起算，总时长封顶。
> - **无活动上限（inactivity limit）**：每次有进展就**重新计时**。
> 运维看配置里的 `timeout: 900` 会自然理解成前者，实现是后者 —— **这是静默的语义漂移**。

## 本机实测（hermes-agent v1.1.2，2027-01-01）

审计器：`scripts/budget_conservation_audit.py`（只读，AST+文本双通道）
自检：3 个负控全 PASS（closed树→0 GAP / 单点复现→精确命中 / delegate schema加预算→BC-04转沉默）
真实安装报 **5 条 finding**（BC-01..BC-05 全部命中）。

| 规则 | 结论 | 实测依据 |
|---|---|---|
| BC-01 | **GAP** 父cap不向子分配 | `agent/iteration_budget.py` docstring 自述：「the parent's cap is `agent.max_turns`, each subagent's `delegation.max_iterations`」→ 「total iterations across parent + subagents can exceed the parent's cap」 |
| BC-02 | **GAP** 子agent无token/花费预算 | `agent/subagents/config.py:769` 只传 `child_max_tokens`（**单次调用的输出上限**），全树 grep 无 `child_token_budget` / `child_budget` / `child_cost_budget` |
| BC-03 | **GAP** timeout=无活动上限 | `agent/subagents/child_run.py:1112` docstring：「`child_timeout` bounds INACTIVITY, not total runtime」+「the budget restarts on every sign of progress」 |
| BC-04 | **GAP** 子agent拿不到任何预算信号 | `tools/delegate_task_tool.py` 的 schema 属性只有 `goal` / `context` / `output_schema` / `images` / `group` —— **没有任何预算或截止期参数**，父agent在协议层就无从指定 |
| BC-05 | **GAP** 只做事后记账，无预留 | `agent/subagents/results.py::settle_child_cost` 事后把子agent花费冲给父agent；全树无 `reserve_budget` / 预分配 |

**注意 BC-02 与 BC-04 是两层不同的缺口**：
- BC-02 = 子agent**执行时**没有独立预算闸门。
- BC-04 = 父agent**连表达意图的接口都没有**（schema 里没这个参数）。

### 同一语义漂移在cron层也成立

`cron/constants.py:14` 同样明说：
> 「the timeout is an *inactivity* limit, not a wall-clock cap, so healthy runs may legitimately exceed it」

并因此给claim TTL留了 `CLAIM_TTL_INACTIVITY_HEADROOM = 3` 的余量。
**同一个坑在两层各出现一次** → 这是架构约定，不是偶发bug。

### 已有技能覆盖的边界（避免重复）

| 已有技能 | 覆盖 | 不覆盖 |
|---|---|---|
| `agent-finops` | 成本**归因**、摊销、缓存经济学 | 预算**传播**与**守恒** |
| `agent-eval-cost-budget-2026` | 评估的**采样/评测**预算 | 运行时agent的预算 |
| `agent-scheduling-reliability` | retry_budget、幂等键、DLQ | 父子agent的预算**分配** |
| `agent-clock-skew-2026` | 取时间的**来源**正确性（单调钟） | 预算**跨边界**怎么传 |
| `agent-delegation-contract-2026` | 委派的**输入侧**契约（范围/工具/阶段门禁） | 委派的**资源侧**契约 |

## 论文依据（两份，都做了独立核对）

### Agent Contracts（arXiv:2601.08815）

合同元组 `C=(I,O,S,R,T,Φ,Ψ)`：输入/输出/技能集/**资源约束R**/**时间边界T**/成功判据/终止条件。

**守恒律（§6.1）**：`Σ_j c_j^(r) ≤ B^(r)` 对所有资源维度 r 成立 —— 与执行模式（串行/并行/层级/竞争）无关。

三种初始分配：**Proportional**（按复杂度 `ω_j` 加权）/ **Equal**（复杂度未知）/ **Negotiated**（子agent申报，协调者封顶）。
**预留缓冲 `B_reserve` 典型 10–15%**，用于协调开销和意外成本。

**动态回收**：`B_available(t) = B_reserve + Σ_{j∈completed}(b_j − c_j)` —— 用不完的预算回到共享池，
高效的子agent事实上补贴超支的子agent，同时总预算纪律不变。

**统一利用率指标**（§5.2）：`utilization(t) = max((t_now − t_start)/τ, max_i c_i(t)/b_i)`
—— 一个数概括「距离任何一条约束边界还有多远」，阈值策略（如 80% 告警）即可。

**硬约束 vs 软约束**（实时系统理论）：硬约束违反=终止；软约束=优雅降级。

**单次调用的固有限制**（§7.1）：token 消耗**只在调用完成后**才知道，streaming 也一样。
→ 合同**无法阻止单次调用超支**，但能**阻止超支后的后续调用**。所以合同的价值主要在**多调用**与**多agent**场景。
这一条很重要：它决定了「预算是软闸门还是硬闸门」的诚实表述。

### 0xClaw（arXiv:2612.28107）

七阶段流水线 + 两个控制器：
- **Budget Router**（Qwen3.5-2B + LoRA）：从工作区状态预测每阶段的**控制元组**
  `c_k = ⟨PHASE, TOKEN, TIME, THINK, REPAIR⟩`，取值域 7×5×3×3×3 = 945 种。
  TOKEN ∈ {0.25,0.5,0.75,1.0,1.25} 缩放 per-call max-tokens；TIME ∈ {low,medium,high} 缩放 timeout；
  THINK ∈ {off,low,high} 设推理强度；REPAIR ∈ {0,1,2} 封顶修复轮数。
- **Deadline Framer**：**无参数、不调用LLM**，把控制元组 + 累计执行日志转成一句**自然语言截止期指令**注入阶段边界。

两个可直接抄的设计：
1. **数字预算不写进提示词。** 论文明确：「Numerical budgets are omitted from m_k by design. Frozen agents track numerical resource state poorly.」
   → 用**定性压力档**（tier）代替数字，agent 才用得上。
2. **防「省下的预算看起来像多出来的」**：`B_used ← max(B_used, B_pred)` —— 短回复不能被算成「给后面阶段腾出了预算」。

实测：pass@1 1.00（与 Claude Code 持平），token 少 59%，代价是挂钟时间约 2.5×。
**这是本技能最该记住的trade-off：省token和保时延是两个相反的杠杆，不要只报一边。**

## 可移植的设计规则

### 规则1：分配在**dispatch之前**，不在**结算之后**

事后记账（`settle_child_cost`）只能告诉你「超了」，不能阻止「超」。
守恒要成立，分配必须先于执行。

### 规则2：三种分配策略要按信息量选

| 你知道的 | 用什么 |
|---|---|
| 每个子任务的复杂度估计 | Proportional（`b_j = ω_j/Σω_k · (B − B_reserve)`） |
| 什么都不知道 | Equal（`(B − B_reserve)/n`） |
| 子agent能申报需求 | Negotiated（**必须封顶**，防超额申报） |

**永远留 `B_reserve`（10–15%）**，这是协调开销的账。

### 规则3：未用完的预算要能回收

`B_available = B_reserve + Σ(b_j − c_j)`。不做回收 = 并行度越高，总消耗越超预期
（每个子agent都按「我拿到的全额」规划）。

### 规则4：区分**硬约束**与**软约束**，并明确告知用户

- 硬（违反即终止）：迭代数上限、调用次数上限。
- 软（违反即降级）：token预算、时间预算 —— 因为单次调用的消耗**事前不可知**。
  诚实的表述是「软闸门」，不是「保证不超」。

### 规则5：**必须 degrade，不要 kill**

超预算时降模型档 / 缩上下文 / 返缓存答案，优于直接拒绝。
`agent-finops` 的同一结论在成本层成立，在预算层同样成立。

### 规则6：给子agent的信号用**定性档**，不用数字

（0xClaw §4.3 的直接结论）子agent是「冻结模型」，追踪数字预算很差。
传递形如「时间紧，交付最小可运行产物后即停」比「剩余 32000 token」有效。

### 规则7：区分**三类超时**并在文档里写明

| 语义 | 回答的问题 | 本机对应 |
|---|---|---|
| 无活动上限 | 「它是不是卡死了？」 | `delegation.child_timeout_seconds`、`HERMES_CRON_TIMEOUT` |
| 挂钟上限 | 「总共最多跑多久？」 | **本机无对子agent的等价物** |
| 硬截止期 | 「到点必须交东西。」 | 只有 `auto_resume_deadline_minutes`（恢复用的，不是运行用的） |

**运维读到的「timeout: 900」默认理解成挂钟上限** —— 写文档时必须写清楚是哪一种。

### 规则8：余量要在**元数据里显式声明**

把 `timeout: 900` 写成 `timeout: 900 (inactivity — resets on progress)`。
配置语义与实现语义不一致时，**唯一的防线是文档和字段名**。

## 落地建议（给本机 Hermes，按成本排序）

1. **零成本**：把 `delegation.child_timeout_seconds` 和 `HERMES_CRON_TIMEOUT` 的语义写进
   `hermes-ops-playbook` —— 目前运维很容易按挂钟上限理解它。
2. **低成本**：给 `delegate_task` 的 schema 加一个可选 `budget` / `deadline` 字段
   （**先只写进context，不做强制**）—— 打开BC-04的接口口子。
3. **中成本**：在 `_build_child_agent` 里按 `delegation.max_concurrent_children` 把父的
   `agent.max_turns` **切分**给子（父的cap ÷ 并发数，留余量），关掉BC-01。
4. **中成本**：dispatch前按任务复杂度预分配子agent的 token 额度，超额即停（关BC-02/BC-05）。
5. **高成本**：把子agent的剩余预算按**定性档**写进 `child_task_message`（关BC-04的自调节部分）。

**注意**：3/4/5 都要改 Hermes 核心代码。本技能是**审计与设计层**，不是实施层。

## 审计脚本

```bash
python3 ~/.hermes/skills/research/agent-budget-conservation-2026/scripts/budget_conservation_audit.py
python3 .../budget_conservation_audit.py --json      # 机器可读
python3 .../budget_conservation_audit.py --hermes-root /path/to/tree
```

- 只读，不写任何文件。
- exit 0 = 审计跑完（**不代表没有 finding**）；exit 2 = 审计器自身坏了（负控失败）。
- 内建3个自检负控，每次运行都跑：
  - A：全闭合的树 → 0 条 GAP（证明它能沉默）
  - B：只复现一个缺口 → 精确命中那一条（证明它不是常亮）
  - C：给 delegate schema 加上预算参数 → BC-04 转沉默（证明探针有方向性）

## 本审计器踩过的坑（可迁移）

1. **匹配前必须归一化空白。** Python docstring 是硬折行的，按「重新折行后的文本」写的正则
   会**静默失配**。本审计器的BC-01证据第一次就没匹配上，因为 `can\nexceed` 跨了行。
   → **凡是匹配源码文本，先 `re.sub(r"\s+", " ", src)`。**
2. **每个探针都要限定作用域。** BC-04 一开始在全树找「remaining budget」，结果匹配到
   **父agent的TUI显示代码** —— 一个会掩盖真实缺口的假阴性。
   → **能力信号只有出现在「能力本该存在的地方」才算证据。**
3. **要区分「单次上限」和「预算」。** `child_max_tokens` 是父的per-call输出上限，
   是**缺口本身**，不是修复。把它列成能力信号会让BC-02自我压制。
4. **负控的fixture也要真实。** 第一版Case B只删了能力信号、没留缺口信号 → 规则正确地没报，
   但这说明我的fixture写错了，不是审计器对。**负控失败时先怀疑自己的fixture。**

## 来源

- https://arxiv.org/html/2601.08815v2 — Agent Contracts（守恒律、分配策略、预留、动态回收、单次调用限制）
- https://arxiv.org/html/2612.28107 — 0xClaw（阶段感知预算分配、Deadline Framer、定性档优于数字预算）
- https://github.com/flyersworder/agent-contracts — 论文参考实现
- 本机源码：`~/.hermes/hermes-agent/agent/iteration_budget.py`、`agent/subagents/{config,child_run,progress,results,spawn}.py`、
  `agent/subagents/config.py`、`tools/delegate_task_tool.py`、`cron/constants.py`
