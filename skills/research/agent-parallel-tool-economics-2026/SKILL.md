---
name: agent-parallel-tool-economics-2026
description: "并行工具调用的经济学 — 发出宽度 vs 实际并发宽度、Hermes 批规划器的串行化规则、每轮往返的缓存重读成本、批处理何时反而更贵"
version: 1.0.0
author: Luna
license: MIT
metadata:
  hermes:
    tags: [agent, tools, performance, cost, parallel, batching]
    related_skills: [agent-finops, agent-context-compression-policy, agent-capability-exposure-2026, agent-tool-effect-semantics-2026]
---

# 并行工具调用的经济学（2026）

## When to Use

- 要评估「并行/批量工具调用」到底省不省钱、省多少
- 看到模型发出了多个 tool_call，但怀疑运行时把它们串行化了
- 要给 agent 写「独立读取请一起发」这类指令前，先确认本机 harness 的批规划规则
- 审计 `tool_calls` 数组宽度、工具并发率、round-trip headroom

## When NOT to Use

- 只是想让模型并发调用几个工具 → 直接读 `agent/tool_dispatch_helpers.py` 的准入表
- 讨论 KV-cache 层的压缩 → 见 `research/kv-cache-compaction-2026`
- 讨论内容压缩/threshold 标定 → 见 `research/agent-context-compression-policy`

---

## ★ 核心区分：发出宽度 ≠ 实际并发宽度

这是整份技能最重要的一条。文献里说的「并行工具调用」通常只统计**模型发出的**宽度，
但真正决定省钱的是**运行时实际并发执行的**宽度。

Hermes 的批规划器（`agent/tool_dispatch_helpers.py::_plan_tool_batch_segments`）
会把模型发出的一批调用**拆成有序的 parallel/sequential 段**：

```
模型发出 [A, B, C]
  → 规划器判定：A 并行安全 / B 并行安全 / C 不是（barrier）
  → 实际执行：[A,B] 并行 | [C] 顺序
```

**结果：发出宽度 3，实际并发宽度 2。** 只报发出宽度会把收益高估。

### 本机实测（Hermes v1.1.0，~/.hermes/state.db，8280 sessions）

> 实测时刻 2026-12-24 08:0x CST。`state.db` 在测量期间仍在被写入（本次 cron 运行
> 自身也在产生工具调用），所以两次跑的轮次总数会差十几轮（29,585 → 29,602）。
> 下面用**后一次**的数字，两次的比例指标一致到小数点后一位。

| 指标 | 值 |
|---|---|
| tool-call 轮次总数 | 29,602 |
| 总工具调用数 | 33,267 |
| **发出**并行轮次（width≥2） | 3,512 = **11.86%** 的轮次 |
| 发出宽度直方图 | `{1:26090, 2:3395, 3:87, 4:26, 5:2, 6:2}` |
| 完全并行的轮次 | 722 |
| 部分并行 | 17 |
| **完全串行化** | **28,863 (97.5%)** |
| 实际并发执行的调用数 | 1,563 |
| **调用并发率** | **4.70%** |

**11.86% 的轮次发出并行批次，但只有 4.70% 的调用真的并发跑。**
两者差 2.5 倍——这就是「看起来在并行、其实在串行」的量化证据。

独立 SQL 复核（`json_array_length` + `json_each`）得到同样的分布，
只读批次 716 个（脚本算 722，差 6 是脚本对 `tool_call` 桥接名与路径作用域的
静态近似误差 + 测量期间的实时写入，方向一致）。

### 串行化原因分布（全部 28,917 次串行化）

| 原因 | 次数 |
|---|---|
| `not_parallel_safe` | 27,897 |
| `interactive_barrier` | 20 |

**被串行化的工具 Top**：`terminal` 20,046 / `execute_code` 6,964 / `tool_call` 211 /
`skill_manage` 185 / `memory` 96 / `browser_exec` 77 / `browser_navigate` 76。

---

## ★ Hermes 批规划器的准入规则（读源码得出，不是猜的）

`agent/tool_dispatch_helpers.py::_classify_batch_admission` 逐条判定，
**任一条不满足即成为 barrier**，把这一批拆开：

1. `_NEVER_PARALLEL_TOOLS`（`clarify`/`manage_connections`/`manage_catalog`/
   `setup_beat`/`set_theme`）→ 交互类，永远串行
2. 参数不是 dict 或解析失败 → `unparseable_args`
3. `_requires_extended_tool_deadline(name)` → 该工具注册了更长的
   `execution_timeout`，并发批次预算不够 → `extended_deadline`
4. 路径作用域工具（`read_file`/`search_files`/`write_file`/`patch`）：
   - reader↔reader 重叠 → 保持并行
   - 任何涉及 **writer** 的重叠 → 关闭当前 run，该调用在冲突落盘后**另起一个新 run**
   - 提取不到路径 → `unknown_scope`（保守串行）
5. `_PARALLEL_SAFE_TOOLS` 名单内 → 并行安全
6. MCP server 需显式 `supports_parallel_tool_calls: true` 才并行
7. 其余 → `not_parallel_safe`

**并行安全的只读工具白名单**（`_PARALLEL_SAFE_TOOLS`）：
`read_file` `search_files` `session_search` `skill_view` `skills_list`
`vision_analyze` `web_extract` `web_search` `image_generate` `connectors__execute`

### ★ `terminal` / `execute_code` 永远串行——本机最大的单点损失

`terminal` **不在** `_PARALLEL_SAFE_TOOLS`，**也不是**路径作用域工具，
所以它**无条件**是 barrier。注意：源码里确实有 `_is_destructive_command()`
（正则识别 `rm`/`mv`/`cp`/`sed -i`/`git reset|clean|checkout`/覆盖重定向），
但它**只用于决定要不要打 checkpoint**，**没有**参与并行准入判定。

→ 也就是说：一条纯读的 `terminal`（`cat`、`grep`、`ls`、`head`）和一条会删文件的
`terminal` 在并发准入上**待遇完全相同**——都串行。

**本机实测**：
- `terminal` + `execute_code` 单调用轮次：**22,163 轮，分布在 6,886 个 session**
- 其中 `terminal` 命令不含 `rm/mv/cp/sed -i/git/覆盖重定向` 的纯读命令：**14,313 轮**

这 14,313 轮纯读命令**在语义上完全可以并发**（互不依赖、只读），
但因为 `terminal` 走的是「整个工具是 barrier」的粗粒度判定而全部串行。

### 规划器还有两条容易被忽略的行为

- **长度为 1 的 run 会被降级为顺序**（`singleton_run`）：并行的收益来自 run 内 ≥2 个调用
- **相邻的顺序段会合并**：所以 barrier 不是「一个调用一段」，而是一整批顺序执行

---

## ★ 价格：每个 round-trip 都要重读一次全量上下文

`research/agent-finops` 已经确立：**协调者/工具轮次是成本主因**，
因为每个 assistant turn 都要重新发一次累积上下文（有缓存时按 cache-read 计费）。

本机实测的量级：

| 指标 | 值 |
|---|---|
| 有 usage 记录的 session 的 API 调用总数 | 37,989 |
| cache-read token 总量 | 3,157,172,303 |
| 若把只读轮次全批量化，理论上可省 round-trip | 27,323 轮（**92.35%** 上限） |
| 理论可省 cache-read token | 2,589,923,073 |
| 实际并发率 | 4.70% |

**但 92.35% 是天花板，不是预测值。** 理由：
1. 它假设每一串相邻的只读轮次都能被模型合成**一轮**发出——现实模型做不到
   （本机实测发出并行率才 11.86%）
2. 它的口径是「完全可并行的只读轮次」，而本机 87% 的轮次是 `terminal`/`execute_code`
   单调用，那些轮次本身**跨轮**不可合并（同一轮只有一个调用，合并需要跨轮）

**正确的用法**：把这个数当作「上限 + 方向」，不要当作「省 X% 成本」的承诺。
论文侧的真实数字要小得多（见下）。

---

## ★ 文献侧的相反证据：批处理不总是省钱

这一节是本技能与论文最重要的分歧点，**不要只记住论文里的正面结论**。

### 反证据 1：批处理后 token 反而涨，端到端成本 +2%

Agency 论文（arXiv:2611.12122，UC Berkeley 等）实测：
- 批处理**移除了 19% 的步骤**（32.0 → 26.0 步）
- 但**新增输入涨了 19%**（34K → 40K token）
- **端到端成本反而 +2%**
- 论文自己的结论：**「现有的 token 或 tool call 优化不保证降低成本，甚至可能推高端到端成本」**

分档看：
- baseline ≤4 次 tool call 的任务 → 成本降到基线的 **0.94**
- 5–15 次 → **0.76**
- ≥16 次 → **0.72**

→ **只有任务本身的 tool call 数量够多，批处理才有正收益。**
短任务批处理反而接近打平。

### 反证据 2：harness 层强制批处理在小模型上不可靠

同一篇论文测了三种强制批处理的方式：
- harness 层强制批处理 → **不可靠**
- 每个 tool call 后追加提示、建议下一轮批 → **不可靠**（还额外增加 turn 和输出）
- 简单一条 user prompt 引导批处理 → **最好**，平均 1.8 个调用/轮，agent 轮数最多减少 **30%**
- 但在小模型（Qwen3.8-27B / GPT-6-Luna）上**多数方式都不可靠**

→ **结论：不要指望 harness 替模型做批处理决策，要用提示引导，而且小模型要实测。**

### 反证据 3：并行度不是越高越好

- cua-speedrun（arXiv:2609.40284）：max effort 下批处理把平均耗时 606.3s → 443.7s
  **且分数 85.62% → 89.62%**；但 **high effort 下批处理让耗时 305.1s → 358.1s
  且分数 81.62% → 79.62%**（更慢**且**更差）
- W&D（arXiv:2602.07359，Salesforce）：并行度从低到高，**所有模型**准确率都单调提升，
  所需轮数持续下降——**但这是深度研究任务**（每轮都是独立网页检索）

**判据：批处理的收益与「单轮内可并行工作的比例」成正比，与「单轮内推理深度」成反比。**
深度研究（宽）适合批处理；写代码改文件（深、依赖强）不适合。

### 正证据的适用边界

- W&D：3 个并行调用/轮 → 成本 **-35.9%**、墙钟时间 **-40.6%**，准确率 66% → 68%
  （100 个 BrowseComp 任务，$102.5 → $65.7）
- From Requests to Sessions（arXiv:2612.11778）：**84.5% 的请求只发一个 tool call**；
  工具执行占活跃 session 延迟的主导（把工具延迟减半 → 1.38× 加速，
  远高于减半 prefill 的 1.09× 和 decode 的 1.16×）；批处理后 P90 延迟在
  并行度 14–28 之间**基本持平**
- Agentic Coding in the Wild（arXiv:2608.00101，Copilot 生产数据）：
  **93% 的工具批次只含一个调用**，并行批次中位宽度是 2，87.5% 不超过 3 个；
  并行集中在只读操作（`get_file`/`get_symbols` 一起发）

→ **本机 11.86% 的发出并行率，与生产 Copilot 的 7% 并行批次占比同一量级。**
「模型不爱批处理」是跨框架的普遍现象，不是本机模型的缺陷。

---

## ★ 本机专属风险：`PARALLEL_TOOL_ROUND` 与「丢失轮次」的恢复

`session_rules/safe_continuation.py` 规定：一个丢失的轮次（lost turn）要靠
「answer-only 步」收尾时，**必须每一轮工具调用都是串行的**（one call per assistant row）。
一轮里只要有 ≥2 个 tool call，就返回 `ContinuationReason.PARALLEL_TOOL_ROUND` 并**拒绝**。

原因写在源码 docstring 里：并行批次里只要有一个调用的结果没落盘，
剩下的一起丢了，无法判断哪些真的执行过——**答案可能撒谎**。

### ★ 但必须说清楚的事实（2026-12-24 实测，v1.1.0）

`safe_continuation.py` 在整个仓库里**只有它自己和它的测试文件引用**
（`grep -rn "safe_continuation" --include="*.py" .` 排除 tests 后**零命中**）。
`evaluate_safe_continuation` / `SafeContinuationVerdict` / `ContinuationReason`
在生产代码里**没有任何调用方**。

提交 `7243d96d4d feat(session_rules): add a fail-closed eligibility check for
answer-only continuation` 引入了这个模块，但**没有接线**。

→ **所以这条规则目前是一个未接线的安全检查，不是在跑的行为。**
把它当成「批处理会导致轮次丢失无法恢复」来限制批处理，是**基于未验证前提的过度约束**。
但它**是明确的设计意图**：上游打算用它 fail-closed 地守住 answer-only 恢复。
如果将来接线，批处理会真的付出这个代价。

**本机中断实测**：`state.db` 里 `finish_reason='interrupted'` 的行 **9 条**，
`display_metadata` 带 `"interrupted": true` 的行 **9 条**（同一批），
且**全部是 `role=assistant` 且 `tool_calls` 为 NULL**（answer 阶段，不是 tool 阶段）。
→ **tool 阶段的中断轮次本机历史里为 0**，批处理的这个代价目前无法用历史数据定价。

---

## ★ 可落地的做法

### 1. 先量，别先改

```bash
python3 ~/.hermes/skills/research/agent-parallel-tool-economics-2026/scripts/parallel_batch_analyzer.py
```

只读 `~/.hermes/state.db`，不改任何东西。输出五段：
发出宽度 / 实际并发宽度 / 串行化原因 / 中断归因 / round-trip 天花板。

### 2. 让并发真正发生（本机最高杠杆的一条）

**把纯读命令从 `terminal` 挪到 `read_file`/`search_files`**，
而不是试图让 `terminal` 并发。

理由：`terminal` 无条件是 barrier，`read_file`/`search_files` 在 `_PARALLEL_SAFE_TOOLS`
里、且走路径作用域准入（本机实测 649 个只读并行批次里绝大多数宽度=2）。
一次改成 `read_file` + `search_files` 的**两个调用发在同一轮**，
就自动获得真正的并发 + 少一次 round-trip 的缓存重读。

**本机规模**：14,313 轮纯读 terminal 命令是可迁移的候选池。

### 3. 提示引导优于 harness 强制

论文实测：harness 层强制批处理不可靠且会多花 turn；
一条简单的 user prompt 引导效果最好（轮数 -30%，平均 1.8 调用/轮），
但**在小模型上要实测**（本机主模型 M3.1-Flash 需要验证）。

Hermes 已经内置了 `PARALLEL_TOOL_CALL_GUIDANCE`（`agent/prompt_builder.py`），
受 `agent.parallel_tool_call_guidance` 配置开关控制（默认 True），
从 cline/cline#11514 移植。**它已经生效，不必重复造。**

### 4. 不要承诺省钱

批处理的收益条件是「单轮内可并行工作比例高」。
本机 cron 任务以「检索 + 写文件 + 提交」为主，写文件天然串行。
**批处理能省的是检索阶段的 round-trip，不是整条链路的成本。**

### 5. 指标要选对

- ❌ 「token 减少多少」——论文已证伪（token 减少 ≠ 成本减少 ≠ 成功，见
  `research/agent-context-compression-policy`）
- ✅ **调用并发率**（本机 4.70%）——直接反映 harness 能力
- ✅ **发出并行率 vs 实际并发率的差**（本机 11.86% vs 4.70%）——直接反映被串行化掉的部分
- ✅ **round-trip 数**（不是 token 数）
- ✅ **cost per solved task**（唯一可跨方案比较的终局指标）

---

## ★ 反例自检清单（写脚本/技能时必跑）

本技能的所有数字都来自真跑。改动脚本时，下面三类反例必须单独跑过
（`scripts/self_check.py` 已经把这 5 条固化成可执行断言）：

```bash
python3 ~/.hermes/skills/research/agent-parallel-tool-economics-2026/scripts/self_check.py
```

| # | 反例 | 必须得到 |
|---|---|---|
| 1 | 空数据库 | 0 轮次的合法结果，**不得**报成「100% 优化」，不得除零崩 |
| 2 | 纯只读并行批次 | 判为 fully parallel，2 个调用并发 |
| 3 | 含 `terminal` 的批次 | 判为串行（`not_parallel_safe`） |
| 4 | 参数不是合法 JSON | 判为 barrier（`unparseable_args`），不得崩 |
| 5 | 数据库文件不存在 | 退出码 1，不得抛 traceback |

**实测：反例真的抓到了 bug。** 第一版脚本的 SELECT 硬编码了 `timestamp` /
`tool_call_id` / `tool_name` 三列，在真实库上正常，但在精简 schema 上直接
`sqlite3.OperationalError: no such column: timestamp`。
→ **教训：只跑真实安装永远发现不了自己的 bug**，schema 假设必须在构造的
反例库上验证。已修法：SELECT 只取真正用到的 6 列，usage 表缺失时降级为
「只报轮次不报 token 价」而不是崩。

脚本 `parallel_batch_analyzer.py` 的 `_admit()` 是对规划器准入逻辑的**静态近似**，
不做 MCP server opt-in、不做 per-tool extended deadline、不解析路径重叠——
它会**偏向串行**。用它的 `executed` 段做绝对值引用时要带上这个误差说明。

---

## 来源

**论文**
- arXiv:2611.12122 — System Optimizations for Cost-Efficient Agent Harnesses (Agency, UC Berkeley)
  https://arxiv.org/html/2611.12122
  批处理 token 反涨 19% / 成本 +2%；harness 强制批处理不可靠；user prompt 引导最好
- arXiv:2602.07359 — W&D: Scaling Parallel Tool Calling (Salesforce AI Research)
  https://arxiv.org/html/2602.07359
  3 调用/轮 → 成本 -35.9%、墙钟 -40.6%、准确率 66%→68%；width/depth 权衡
- arXiv:2612.11778 — From Requests to Sessions (大规人类驱动 agent 负载刻画)
  https://arxiv.org/html/2612.11778
  84.5% 请求只发一个 tool call；工具执行是延迟主导（1.38× vs 1.09×/1.16×）
- arXiv:2608.00101 — Agentic Coding in the Wild (Copilot 生产数据)
  https://arxiv.org/html/2608.00101v1
  93% 批次单调用；并行集中只读；87.5% 不超过 3 个
- arXiv:2609.40284 — cua-speedrun (计算机使用 agent 速度基准)
  https://arxiv.org/pdf/2609.40284
  批处理在高 effort 下变慢**且**变差 → 并行度不是越高越好
- arXiv:2611.26346 — Context as a Resource (并发 agent 的上下文调度)
  https://arxiv.org/pdf/2611.26346
- arXiv:2603.18897 — PASTE: 并行化工具执行与 LLM 生成
  https://arxiv.org/pdf/2603.18897v3
  任务完成时间 -43.5%；把工具执行提前到 LLM 生成期间
- arXiv:2601.14192 — Toward Efficient Agents 综述
  https://arxiv.org/html/2601.14192v2
  LLMCompiler 编译器式并行调度；「并行减少墙钟延迟，但并不自动高效」

**本机源码**
- `agent/tool_dispatch_helpers.py` — `_classify_batch_admission` /
  `_plan_tool_batch_segments` / `_PARALLEL_SAFE_TOOLS` / `_NEVER_PARALLEL_TOOLS` /
  `_is_destructive_command`（仅用于 checkpoint，不参与准入）
- `agent/prompt_builder.py` — `PARALLEL_TOOL_CALL_GUIDANCE`
- `session_rules/safe_continuation.py` — `PARALLEL_TOOL_ROUND`（未接线）
- `agent/tool_executor.py` — `_resolve_concurrent_tool_timeout`

**本机数据**
- `~/.hermes/state.db`（72,023 messages / 8,280 sessions / 33,247 tool calls）
- 脚本：`scripts/parallel_batch_analyzer.py`（只读）
