---
name: agent-failure-attribution-2026
description: Use when diagnosing why an agent run failed, attributing a failure to a step or layer, or measuring error accumulation in a trajectory. Covers episode-record fault attribution, error token density, harness-vs-agent failure layering, and the evidence-ignored finding. Contains two runnable scripts that measure local Hermes sessions.
triggers: [failure attribution, 失败归因, 归因, 故障定位, error token density, ETD, 错误密度, 上下文污染, contextual pollution, harness fault, harness层故障, episode record, 轨迹归因, decisive step, 决定性步骤, 传播链, fault propagation, 恢复范围, restore reach, 长程失败, long-horizon failure, 失败分层, incident root cause, 事故根因, agent 失败原因, 为什么失败, 复盘失败]
owner: hermes-evolution
created: 2026-12-19
updated: 2026-12-19
paper: arXiv:2611.13254 (Dependable Long-Horizon LLM Agents, Villanova) / arXiv:2611.35727 (The Cost of Failure, XJTU+PKU+NLPR) / arXiv:2604.11978 (The Long-Horizon Task Mirage, HORIZON)
tags: [failure-attribution, episode-record, error-token-density, harness-fault, fault-propagation, long-horizon, incident-root-cause, observability]
related_work: skills/research/long-horizon-terminal-bench (长程基准的评测方法论与停止时机) / skills/research/agent-fault-detection-otel (span 模型与故障检测遥测) / skills/research/agent-judge-agreement-metrics (judge 一致性度量) / skills/research/agent-context-compression-policy (压什么何时压) / skills/research/counterfactual-trace-auditing (技能行为级归因) / skills/agent-runtime-guardrails (运行时在线拦截)
---

# Agent 失败归因 — Episode Record / ETD / 失败分层

> 与既有技能的分工：
> - `long-horizon-terminal-bench`：**长任务怎么测**（dense reward、false finish、停止时机）。
> - `agent-fault-detection-otel`：**怎么埋点**（span 模型、runaway 检测）。
> - `agent-context-compression-policy`：**怎么省 token**（压什么/何时压）。
> - **本技能**：**失败发生在哪一步、哪一层**——从症状回溯到源头，并量化错误在上下文里的累积税。
>
> 触发词：失败归因 / 故障定位 / 为什么失败 / ETD / 上下文污染 / harness 层故障 / 事故根因

---

## 0. 三条核心结论（最高价值）

> **① 绝大多数失败不是 agent 的错。**
> 本机实测 40 条 cron 事故：**85% 不是 agent 层**（50% harness/infra + 35% script 层），
> 真正 agent 层只占 10%。论文 arXiv:2611.13254 在 Who&When 语料上测得 45% 是 harness 层，
> 且语料把其中 21/25 条**归咎于并非真正负责的 agent**。
> → **症状分类法（"agent 犯了规划错误"）在这两层上系统性地指错方向。**

> **② 证据通常早就在轨迹里，只是没人用。**
> 论文：72% 的失败 run 在出错前**已经包含**与错误信念矛盾的信息，其中 88% **没有任何 agent 采取行动**；
> 31% 的 run 有人标记了偏差，但**没有一个响应真正移除了被污染的状态**。
> 典型模式：replan 换了下一个动作，却**保留了导致循环的那个信念**，于是循环换个形态回来。
> → 检测不是瓶颈，**响应不改变状态**才是瓶颈。

> **③ 失败内容留在上下文里会持续收费。**
> 论文 ETD（Error Token Density）= 失败内容占历史 token 的比例。
> ALFWorld 上：ETD=0 时成功率 40.1%，ETD≥0.4 时掉到 6.7%。
> 受控插入实验：**固定环境状态与剩余预算**，插入失败轮次比插入 token 匹配的中性轮次
> **额外降低 1.9–3.8 个百分点**；删掉两轮失败内容可提升 13.6–20.0 个百分点。
> → 失败内容不是惰性的，它污染后续决策。

---

## 1. Episode Record：症状分类法不够用

### 1.1 三种视角的分工

论文明确指出传统分析的停止点：失败被贴一个标签（"task derailment"、"incorrect verification"），
或标一个"负责的 agent 和步骤"——**两者都没有说错误从哪进入、什么状态把它带到了症状点、
轨迹里有没有东西反驳过它、哪种控制本可以抓住它**。

| 视角 | 提供什么 | 缺什么 |
|---|---|---|
| 症状分类法 | 便宜的流行度统计 | 不知道控制要在哪个**阶段**动作、查哪个**状态** |
| 状态中心分析 | 标出脆弱的状态项 | 不知道信息**从哪进入**、状态怎么变的 |
| **Episode Record** | 事件顺序 + 消息 provenance + 执行记录 | 需要轨迹级的中间状态才可用 |

论文 Table 11 的直接演示——同一个 MAST 标签 "incorrect verification" 分到 44 个 run，
实际有**五种不同的 origin**：16 次错误决策、16 次捏造、6 次损坏的交接、4 次误读观察、2 次缺陷简报。
**verifier 在这五种里都签了字，但它本该查的东西完全不同。**

### 1.2 Episode Record 的字段骨架

```
E = ⟨ O, I_E, L, D, C, M, σ, U ⟩
   origin | 受影响的不变量 | 依赖链 | 检测 | 响应 | 症状 | 评估尺度 | 不确定性
```

落地时最关键的 7 个字段（论文的 38 字段里最吃重的部分）：

| 字段 | 内容 | 为什么重要 |
|---|---|---|
| **Origin** | 步骤 + 阶段(P0–P7) + 状态域(R1–R6) + kind | kind 用判定树分类，避免标注者分歧：**specification**（简报本身有缺陷，agent 不可能知道）/ **fabrication**（断言了未观测的事实）/ **integration**（输入里的观察被误读或丢弃）/ **decision**（信息充分但选择错）/ **interface·environment·coordination** |
| **Propagation** | 复用被污染状态的跳数、跨越的状态域、H1–H7 动力学 | 区分"引入错误的步骤"和"只是继承错误的步骤" |
| **Symptom** | 症状步骤 + 与 origin 的距离 | 距离大 = 早期错误被藏得深 |
| **Evidence** | 有无信息反驳该错误信念；去向：**used** / **acknowledged but not acted on** / **in input but never mentioned** / **never seen** | 这一栏直接给出"检测没做"还是"检测了没改" |
| **Detection & Response** | 谁标记了偏差、响应是什么、**响应是否真的移除了被污染的状态** | 论文实测：34 个 run 有响应，**没有一个移除了被污染状态**，4 个只移除了一部分 |
| **Controls** | 哪些控制族能看到并触达；标注 primary | 见 §3 |
| **Restore reach** | 把 agent 自身状态恢复到 origin 之前是否够用 | 决定该做 checkpoint 还是改计划/策略 |

### 1.3 两组坐标系

**执行阶段 P0–P7**（描述"什么时候"）

| | |
|---|---|
| P0 | Scope and authorize（定目标、约束、验收、权限、预算） |
| P1 | Deliberate and decompose（选/改计划、动作、委派） |
| P2 | Dispatch and execute（发出并执行工具/模型/agent 调用） |
| P3 | Observe and integrate（解释结果，更新工作或持久状态） |
| P4 | Verify and decide（评估有效性、进展、完成度） |
| P5 | Recover and escalate（重试、重规划、恢复、补偿、移交控制权） |
| P6 | Terminate and hand off（交付或接受完成、发布结果、转移责任） |
| P7 | Audit and govern（审查轨迹与事故、指派 owner、更新策略） |

**状态域 R1–R6**（描述"影响了什么"）

| | |
|---|---|
| R1 | Model and compute（硬件、权重、KV、调度） |
| R2 | Task and knowledge state（目标、计划、上下文、证据、摘要、记忆） |
| R3 | Action/observation interface（schema、解析器、API client、浏览器与 shell 进程） |
| R4 | Environment and artifacts（仓库、文件、数据库、服务、内容、已释放的外部效果） |
| R5 | Coordination state（共享内存、消息、ownership、委派与交接记录） |
| R6 | Human/organizational control（审批、策略、审计访问、问责、事故响应） |

**错误动力学 H1–H7**（描述"怎么持续/扩散"）

| | |
|---|---|
| H1 | Repeated exposure（同一事件获得更多机会） |
| H2 | Contamination（被污染的状态被保留并复用） |
| H3 | Drift（偏离了明确的参照） |
| H4 | Cascade（一个错误影响多个后续事件） |
| H5 | External impact（恢复遗漏了已释放的外部后果） |
| H6 | Observability debt（诊断需要缺失的依赖信息） |
| H7 | Resource exhaustion（执行或恢复超出预算） |

### 1.4 论文的量化发现（95 个失败 run，6 个多 agent 系统）

- **错误进入得早**：origin 中位数在 run 的 **0.18** 处，距症状的中位数是 **0.67** 的 run。
  origin 集中在 **P1–P2（深思与执行）**、**R2（任务与知识状态）**。
  在 88 个 Who&When 轨迹中，有 **37 个** 的 origin **早于**语料标注的"决定性步骤"。
  → **按症状步骤归因会系统性指晚了。**
- **origin 到症状的距离按 kind 分**：decision 类 6 步（n=35）、fabrication 类 5 步（n=25）、
  misintegrated observation 类 8.5 步（n=10）。
  **捏造的事实通常几轮内就被接受并上报，误读的观察会被携带得更久。**
- 26 个 run 存在第二个因果独立的 fault，其中 8 个次生事件是 harness fault。
- 72 个 run 以错误输出结束，23 个根本没有产出答案（stall / 截断 / 预算耗尽）。

---

## 2. ETD：失败内容的累积税

### 2.1 定义与论文数字

```
ETD(τ) = |τ_err| / |τ|
  τ_err = 失败动作及其错误反馈所占的 token
  |τ|   = 累计交互历史的全部 token
```

论文（Qwen3-8B，ALFWorld 自然 rollout）：

| 最终 ETD | 成功率 |
|---|---|
| 0 | **40.1%** |
| (0.0, 0.1) | 16.7% |
| [0.1, 0.2) | 14.1% |
| [0.2, 0.4) | 11.7% |
| ≥ 0.4 | **6.7%** |

**受控干预**（固定环境状态 + 剩余动作预算，从同一前缀分支）：

| 干预 | ρ=0.25 | ρ=0.50 |
|---|---|---|
| 插入 1 轮失败 | −4.7 pp | −4.3 pp |
| 插入 3 轮失败 | −8.2 pp | −8.8 pp |
| 插入 1 轮中性（token 匹配） | −0.9 pp | −2.3 pp |
| 插入 3 轮中性（token 匹配） | −5.6 pp | −5.9 pp |
| **删除 1 轮失败** | **+2.5 pp** | **+2.0 pp** |
| **删除 2 轮失败** | **+20.0 pp** | **+13.6 pp** |

→ 失败内容造成的**额外**损失是 1.9–3.8 pp（扣除 token 增长带来的中性损失后）。
删除的收益（+13.6~20.0 pp）远大于插入的损失，因为删除同时移除了内容和 token。

**跨域失败条件化表现**（15 个模型×环境组合，**全部 15 组**含错误的轨迹成功率更低）：

| 环境 | 模型 | 整体 SR | 含错误 SR | 无错误 SR | 差距 |
|---|---|---|---|---|---|
| ReTool | GPT-5 | 65.5% | 61.5% | 90.9% | 29.4 pp |
| OpenThinkImg | Doubao-Seed-1.6 | 73.1% | 10.0% | 75.7% | **65.7 pp** |
| OpenThinkImg | GPT-5 | 48.9% | 19.8% | 71.4% | 51.6 pp |
| ALFWorld | Qwen3-8B | 31.4% | 8.2% | 40.1% | 31.9 pp |

**关键读法**：Qwen3-VL-8B 只有 **1.4%** 的轨迹含错误，但那 1.4% 的成功率只有 16.2%，
而无错误子集是 73.8%。**"错误频率低"和"错误后表现好"是两个独立指标，必须分开报。**

### 2.2 论文给的训练原则

> **在失败反馈进入未来上下文之前，减少可避免的执行失败。**

TFAS（Tool-Feedback Advantage Shaping）：把 task-success advantage 和 trajectory-level
execution-validity advantage **分别归一化后凸组合**：
`Ā = (1−λ)A_global + λ A_tool`。
6 个模型×环境设置全部提升，ETD 相对 outcome-only RL 降 **26.5–67.7%**
（ALFWorld Qwen3-8B：8.7% → 2.8%）。

**反直觉细节**：同一个辅助信号加在 **reward 层**（Tool Valid Reward）反而**抬高** ETD
（ALFWorld-4B：23.7% → 36.1%）。**归一化的位置和信号一样重要。**

### 2.3 本机实测（`scripts/etd_analyzer.py`）

在真实 `~/.hermes/state.db` 上跑（347 个 cron session，tool_call_count ≥ 4）：

```
ETD=0          222 (64.0%)
(0.0,0.1)      114 (32.9%)
[0.1,0.2)        5 ( 1.4%)
[0.2,0.4)        4 ( 1.2%)
>=0.4            2 ( 0.6%)

含至少一次失败工具调用的 session：125/347
工具级失败率：243/8171 = 3.0%
持久污染点（cum ETD ≥ 0.10 后不再回落）：11/347 (3.2%)
```

**本机 ETD 远低于论文的 ALFWorld 分布**——这不是"论文错了"，而是**任务性质不同**：
本机 cron 任务是"网络检索 + 写文件 + 提交"，错误多为一次性网络/脚本错误且被立刻绕开；
ALFWorld 是"连续具身操作"，错误会改变环境状态并级联。**ETD 的分布是任务属性，不是模型属性。**

> ⚠️ **一个必须复算的口径陷阱**：本机 `sessions.input_tokens` **不含 cache_read_tokens**。
> 直接用它当"喂给模型的上下文总量"分母，会把污染占比算到 **>100%**（实测出现 294.6%）。
> 正确分母是 `input_tokens + cache_read_tokens + cache_write_tokens`。
> 修正后全机污染占比 **0.1%**（818,269 / 549,979,856 token）。

### 2.4 本机扩展指标：re-feed cost（论文没有的本地化指标）

论文的 ETD 是整条轨迹的标量。对长跑 agent 更有用的问题是**"污染从哪一轮开始"**，
以及**"这次失败被重复喂了多少次"**。

- **污染点（contamination point）**：第一个使得"此后所有轮次 cum ETD 都 ≥ 阈值"的轮次。
  本机 11/347 (3.2%) 的 session 存在持久污染点。
- **re-feed cost**：失败内容留在上下文里，会在**之后每一次 API 调用**被重新呈现。
  设该 session 的 `api_call_count = N`，失败发生在第 i 轮，则它被呈现约 `N − i` 次：
  ```
  refeed_tokens = Σ_{失败轮 i}  pollution_tokens(i) × (N − i)
 污染占比 = refeed_tokens / (input + cache_read + cache_write)
  ```
  本机最坏的一个 session：189,441 re-fed token，占其上下文总量的 **12.1%**。

**这个指标的可操作性**：它直接指出"哪一轮的错误正在持续收费"，
而不是笼统地说"这条轨迹错误多"。

---

## 3. 控制族：建什么才真的有用

论文 Table 4 在 95 个失败 run 上测了每个控制族"能看到并触达"的比例：

| 控制族 | Primary | Any | 占比 |
|---|---|---|---|
| **JUDGE**（独立 judge 读未被使用的证据） | 11 | **70** | **74%** |
| **TC**（准入时固定的任务契约 / scope 规则） | **17** | 64 | **67%** |
| EVS（对环境重新核验信念） | 17 | 41 | 43% |
| STALL（停滞/终止规则） | 14 | 38 | 40% |
| PROV（存储事实的 provenance） | **20** | 36 | 38% |
| HUMAN（人工复核） | 0 | 31 | 33% |
| POL（运行时策略） | 3 | 30 | 32% |
| TEST（测试/预言机） | 8 | 20 | 21% |
| COORD（协调协议） | 4 | 18 | 19% |
| IFS（信息流隔离） | 1 | 4 | 4% |
| **CKPT**（本地 checkpoint/恢复） | **0** | **1** | **1%** |

**读法（反直觉）**：

1. **大家最常建的 CKPT 几乎无用（1%）**。恢复 agent 自身状态只在 **35/95** 个 run 里够用；
   在 **56** 个 run 里，fault 位于**计划或策略**中，恢复只会**原样重放**同一个错误。
   → **先修计划/策略，再考虑 checkpoint。**
2. **最有效的是"读没人用的证据的独立 judge"（74%）**——不是更强的模型，是**换信息源**。
3. **作为"最直接控制"排第一的是 PROV（20 个 run）**，大多是捏造：
   "无来源的事实不得入库"这类规则能挡掉。
4. **TC（准入时固定任务契约，67%）与 STALL（停滞规则，40%）性价比很高**，但很少被建。

### 3.1 控制族 ≠ 装饰，要看"边界能不能触达"

论文强调：控制有两个独立条件——**inspection basis 能看到偏差**，且**boundary 能到达受影响状态**。
只满足一个不算。

### 3.2 论文给部署方的对照表（Table 12，倒过来写）

| 如果 agent… | 考虑的控制 | 应当索要的证据 |
|---|---|---|
| 释放不可逆效果 | 暂存；带 replay/fork 的效果日志；provider 去重 | 注入超时与恢复下的重复率与残余影响 |
| 读取不可信内容/工具 | 数据-权威分离；确定性权限策略；工具 provenance | 匹配权限下的攻击成功率与效用 |
| 保持长寿命/共享记忆 | 每项的 provenance 与消费者；失效；基于决策的压缩 | 匹配预算下的撤回成功率与决策保真度 |
| 依赖模型 judge | 独立证据；注入违规评测 | worker 自己错误上的误接受率 |
| 协调多个 agent | 强制 ownership；版本化交接；有界终止 | 共享源故障下同等预算的表现 |
| 运行数小时或跨会话 | 任务状态对环境核验；对账 | 按 horizon 分量的 pass^k 与检测延迟 |
| 需要人工审批 | 效果与证据的审阅包；策略集对准可靠性目标 | 该目标下的审阅负荷与残余错误 |

---

## 4. 长程失败的"成分漂移"（HORIZON，arXiv:2604.11978）

第三个角度，与前两个互补：**长程失败不是成功率下降，而是失败成分的结构性转移。**

- 3100+ 轨迹、4 个域（Web / OS / Embodied / Database）、GPT-5 系 + Claude-4。
- **7 类失败分类**（FMEA 启发，PFMEA = 过程级风险，DFMEA = 设计级风险）：
  - **PFMEA 72.5%**：环境交互、执行期未遵循/误解指令、规划错误（子规划/动作顺序）、历史错误累积
  - **DFMEA 27.5%**：记忆机制限制、**灾难性遗忘**、**错误假设**
- **关键性质：7 类是正交维度而非互斥类别**。一条失败轨迹可以同时有
  Catastrophic Forgetting（丢了约束）、False Assumptions（误读环境状态）、
  History Error Accumulation（累积早期错误）。
  → 诊断价值在于："这不是'规划错误'，而是**规划错误源于灾难性遗忘**"，
  这指向**架构干预（显式约束跟踪）**而不是训练干预（更多规划样例）。
- **horizon 度量（agent-independent）**：
  - **Intrinsic Horizon H\***：最优策略完成任务的最小有效动作数（"找并购买 200 美元以下无线耳机" H\*=8）
  - **Compositional Depth s**：嵌套子目标/条件分支数（纯顺序 s=1）
  - 两种扩展方式：**Depth Extension**（H\*(s) = H\*_base + Δ(s)）与
    **Breadth Extension**（H\*_breadth(s) = ΣH\*_i + ε(s)，ε 是多目标协调开销）
- **judge 可信度**：轨迹级 LLM-as-a-Judge 在 40 条轨迹 pilot 上
  **人-人 κ=0.61，人- judge κ=0.84**。
- **域间差异**：Embodied 在很小步数增加下就急剧崩塌；Web 在相当步数下更稳，
  但依赖链更长（跨页面、表单、验证）。进入崩塌区后 **Web/OS/Database 域的模型差距显著收窄**，
  成功率都收敛到低位——**长程失败主导时，模型差异被抹平**。

---

## 5. Harness 层故障：症状分类法看不见的一整类

论文最有冲击力的一节（§4.6）：

> 标注 Magentic-One 轨迹时反复看到同一个结尾：orchestrator 的 progress-ledger 调用
> 被模型供应商的**内容过滤器**以 HTTP 400 杀掉，之后实验脚本打印了一个
> **没有任何 agent 产出过的 FINAL ANSWER**。

- 确定性扫描全部原始 Who&When 轨迹：**58 个手工 run 中 26 个（45%）**有这个崩溃，
  其中 **25 个**以这种 fallback answer 结束；126 个算法生成的 run 中 **0 个**。
- 语料把这 25 个 run 中的 **21 个**归咎于 orchestrator 以外的 agent（主要是 web surfer）。
- 在 episode record 里这是 **P6 termination fault + interface 域（R3）**——
  **既不是 agent 层的症状分类法能表达的，也不是"负责 agent"标签能表达的。**
- 论文的推论直指评测方法论：**在有 harness fallback answer 的 run 上评归因方法，
  等于给一部分根本不是 agent 产出的答案打分。**

### 5.1 本机复现（`scripts/failure_layer_attribution.py`）

对本机 `~/.hermes/cron/executions.db::cron_incidents` 全部 40 条事故，
**不信任 failure_type 标签、按错误文本独立分类**：

| 层 | 条数 | 占比 |
|---|---|---|
| **harness/infra** | 20 | **50%** |
| **script-layer** | 14 | **35%** |
| **agent-layer** | 4 | **10%** |
| other | 2 | 5% |

→ **非 agent 层合计 85%**，论文在另一语料上是 45%。**方向一致，本机比例更高。**

本机 harness/infra 层的具体形态：

| 形态 | 出现次数 |
|---|---|
| HTTP 429 / 2067 Token Plan 配额耗尽 | 8 |
| `GatewayUnavailableError`（draining / incompatible） | 3 |
| cron worker 派发失败 / 启动后退出 / ownership 确认失败 | 3 |
| admission missing / lost durable fire claim / execution unverified | 4 |
| HTTP 402 insufficient balance | 2 |

**这 8 条配额类故障本机已有熔断器覆盖**（见记忆里的 quota_circuit_breaker 条目），
说明"先建控制再归因"的顺序是对的。

### 5.2 ETD 与失败层的关系（本机实测）

| | n | median ETD | median 工具失败率 | median 工具数 |
|---|---|---|---|---|
| CLEAN（无事故） | 333 | 0.0000 | 0.0000 | 16 |
| INCIDENT（有事故） | 16 | 0.0026 | 0.0106 | 80 |
| ├ agent 层 | 4 | 0.0094 | 0.0426 | 94 |
| ├ harness/infra | 7 | 0.0000 | 0.0000 | 35 |
| └ script 层 | 3 | 0.0014 | 0.0106 | 94 |

**读法（重要）**：
- **harness/infra 层事故的 ETD 中位数是 0.0000**——
  这些失败**根本没在 agent 的上下文里留下错误**，是外部把它打死的。
  **这类故障无论怎么改 prompt / 改 skill / 改模型都没用。**
- **agent 层事故的 ETD 和工具失败率最高（0.0094 / 0.0426）**——
  这些才真的是"agent 在自己的上下文里走错了"。
- **INCIDENT session 的工具数中位数是 CLEAN 的 5 倍（80 vs 16）**——
  长任务跑得越久，越容易撞上外部故障。**但长任务本身不是失败原因，是暴露窗口。**

---

## 6. 落地规则（可直接执行）

### 6.1 排查一个失败 run 的顺序

1. **先分层，再归因。** 判断这是 agent 层 / harness 层 / script 层。
   harness 层（gateway 崩溃、配额、claim 丢失、worker 派发失败）**不要去查 agent 的思维链**——
   那条轨迹里根本没有错误信息。
2. **找 origin 而不是 symptom。** 论文实测 37/88 的 origin **早于**标注的决定性步骤。
   问"错误信念从哪一轮进入"，不是"哪一轮出的问题"。
3. **检查 Evidence 栏。** 72% 的失败轨迹里**已经有**反驳信息。
   先确认"证据是否进了上下文"（integration 被丢弃？还是压根没看到？），
   再确认"看到后有没有改变状态"（论文：88% 没有；34 个有响应的 run，**0 个**移除了污染状态）。
4. **replan 陷阱**：换了下一步动作但**保留了致错的信念** → 循环换个形态回来。
   恢复时必须**移除被污染的状态**，不是重画计划。

### 6.2 建控制时按实测优先级

| 优先级 | 控制 | 论文实测触达率 |
|---|---|---|
| 1 | **独立 judge 读"没人用的证据"** | 74% |
| 2 | **准入时固定任务契约 / scope 规则** | 67% |
| 3 | **对环境重新核验信念**（不信自己的记忆，去查） | 43% |
| 4 | **停滞/终止规则**（连续 N 轮无进展就升级，不要无限等） | 40% |
| 5 | **存储事实的 provenance**（无来源不入库） | 38% |
| 低 | **本地 checkpoint/恢复** | 1%（且 56/95 的 run 恢复只会重放同一个错误） |

### 6.3 控成本时先管失败内容

论文的训练原则反过来就是工程原则：
> **在失败反馈进入未来上下文之前，减少可避免的执行失败。**

- 本机实现：**失败工具调用后立刻验证下一步是否真的换了策略**，
  而不是把同一个错误留在上下文里陪着后续 50 轮。
- **re-feed cost** 指标可以直接用：`scripts/etd_analyzer.py` 的 Top-12 列表指出
  哪几个 session 的失败内容正在反复收费。
- 注意与 `agent-context-compression-policy` 呼应：那份讲"压什么"，
  本技能讲"**失败内容尤其不该留**"——ETD 提供的正是"哪些内容不该留"的判据。

### 6.4 给本机 agent 的三条具体改动

1. **ETD 监控**：`scripts/etd_analyzer.py` 可以挂成 no-agent cron，
   盯 `>=0.1` 的 bucket 和 re-feed cost Top-N，而不是只看成功率。
2. **配额类故障已在熔断器覆盖**，但 8/40 的事故仍是配额——
   说明熔断器只解决"撞墙后的恢复"，没解决"为什么会撞到那么多次"。
   **连续的 429 本身是配置问题（额度不够），不是 agent 问题。**
3. **script 层 35%**：本机 14 条 script 层事故里，GitHub 版本检测脚本
   因"GitHub 不可达（SSL）"反复 exit 1——**这是网络可达性问题，
   不是脚本逻辑问题**。修脚本没用，要修取数路径（走镜像）。

---

## 7. 两个脚本（本机可跑）

```bash
cd ~/dotfiles/skills/research/agent-failure-attribution-2026/scripts

# ETD 分布 + re-feed 成本 Top-N（默认扫 500 个 cron session）
python3 etd_analyzer.py --limit 500

# 单个 session 的逐轮 ETD 曲线
python3 etd_analyzer.py --session <session_id>

# 事故分层归因（harness vs agent vs script）
python3 failure_layer_attribution.py

# 机器可读
python3 etd_analyzer.py --json
python3 failure_layer_attribution.py --json
```

两个脚本都是**只读**打开 `~/.hermes/state.db`（`mode=ro`），不写任何东西。

### 7.1 写脚本时踩过的坑（复用时注意）

| 坑 | 症状 | 正确做法 |
|---|---|---|
| **假阳性：把成功的 web_extract 当失败** | 一个 30KB payload 里 5 个 URL 有 1 个带 `"error"` 字段，整个工具被算成失败 | 工具名是 `web_search`/`web_extract` 时，payload 是**文档**不是状态信封；只有顶层 `status=="error"` 或顶层 `error` 字符串才算失败 |
| **`exit_code != 0` 太宽松** | `grep`/`diff` 无匹配返回 1，是正常语义不是失败 | 只信 `exit_code < 0`（信号/kill）、`== 124`（超时），或伴随 stderr/Traceback |
| **`tool_name` 列基本是 NULL** | 拿不到工具名就没法区分信封和文档 | 从 assistant 行的 `tool_calls` 建 `tool_call_id → name` 映射 |
| **`input_tokens` 不含 cache_read** | 污染占比算出 >100%（实测 294.6%） | 分母用 `input + cache_read + cache_write` |
| **失败轮次的动作文本不在 tool 行** | ETD 只算反馈不算动作 | 保守加一个固定动作 footprint（40 字符） |
| **执行结果的 `status` 字段与 Hermes 事件流分离** | 误判 | 失败判定必须以 `result["status"]` 为准，不能只看事件流里的 `tool.end` |

---

## 8. 局限（不要过度外推）

- 论文的样本：95 个失败 run（Who&When 184 条中的手工子集 + MAD 19 条），
  软件与问答任务占多数；**只读已发布轨迹**，很多 benchmark 只发布终态，
  所以 propagation 很少可观测。
- 本机样本：347 个 cron session（tool≥4）、40 条事故。**ETD↔完成率的有效样本只有 17 条
  （16 成功 / 1 失败）——n=1 的失败组不能支撑任何相关性结论。**
  本机**没有**复现论文的"ETD 越高成功率越低"曲线；能复现的是
  **"失败分层"结论**（85% 非 agent 层）和 **"harness 层故障 ETD=0"**。
- 本机 ETD 分布比论文好得多（64% 为 0 vs 论文 ALFWorld 大多非 0），
  **不要把本机数字套到长程/具身任务上**。
- 论文自己也提醒：控制会引入成本和新的失败路径——
  搜索与投票耗算力、provenance 耗存储、审批耗注意力、**压缩可能丢约束**、
  保守检查会拒绝合法动作、暂存增加延迟。
  且 trace 长度对质量的影响**至今没有被测量**，
  所以合规完成率、未恢复影响、延迟、算力、人力成本**必须一起报**。

---

## 9. 来源

- arXiv:2611.13254 — Dependable Long-Horizon LLM Agents: A Trajectory-Centered Empirical Study
  of Where Errors Enter and Which Controls Reach Them (Villanova)
- arXiv:2611.35727 — The Cost of Failure: Quantifying the Downstream Impact of Error Histories
  in LLM Agents (XJTU / PKU / NLPR)
- arXiv:2604.11978 — The Long-Horizon Task Mirage? Diagnosing Where and Why Agentic Systems Break
  (HORIZON)
- arXiv:2503.13657 — Why Do Multi-Agent LLM Systems Fail? (MAST，论文引用的分类法来源)
