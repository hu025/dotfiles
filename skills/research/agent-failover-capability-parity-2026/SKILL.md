---
name: agent-failover-capability-parity-2026
description: 故障转移能力对等层 — 换模型时目标模型能不能接住这个请求，能力差异是否被告知。Use when auditing fallback chains, model failover, quota-breaker model swaps, silent capability downgrade, or when a task involves provider/model switching.
trigger: 故障转移 / 降级 / fallback 链 / 换模型 / 静默降级 / 能力对等 / failover / capability parity / silent downgrade / tool_choice 兼容
version: "1.0"
author: saber
tags: [agent, failover, reliability, capability-parity, silent-failure]
related_skills: [agent-observation-fidelity-2026, agent-termination-gate-2026, agent-schema-contract-drift-2026, agent-resource-fencing-2026, hermes-ops-playbook]
---

# 故障转移能力对等层 (Failover Capability Parity)

## 核心命题

> **路由**是为任务选模型。**故障转移**是因为当前模型失败了、在对话中途换模型，
> 而对话历史里还留着旧模型写的工具调用。
> 这是两份不同的契约。

故障转移换走模型时，**新模型必须能接住这个请求**——同样的上下文窗口、
同样的工具调用语义、同样的输出预算。这件事一旦不成立，失败是**静默的**：
HTTP 200，agent 照常输出，损失藏在内容质量里。

本机实测的定性：**Hermes 有 6 个「换模型」相关的门禁位，只落地了 1 个。**

## 本机实测结论 (2026-12-30, hermes-agent v1.1.2)

审计器：`scripts/failover_capability_parity_audit.py`（AST 调用图 + 活体配置解析）
负控：15/15 PASS（负控 + 变异测试双层；含「finding 不得重复」通用不变量 N6c）

真实安装当前报 **8 条 finding**（唯一问题数一致）。

### 六个门禁位，只有一个是真的

| 门禁位 | 状态 | 实测依据 |
|---|---|---|
| B1 换模型时重指上下文压缩器 | **PASS** | `bind_route_entry()` → `_update_fallback_context_compressor()` |
| B2 换模型时重解输出 token 预算 | GAP | `update_model()` 调用**不传** `max_tokens=`，沿用旧模型预留 |
| B3 校验 tool_choice / parallel_tool_calls | GAP | `try_activate_fallback` / `_should_skip_fallback_candidate` / `bind_route_entry` 三个函数里**零个** tool-control 调用 |
| B4 链路级 pre-flight 预检 | GAP | 换模型前无任何整链校验 |
| B5 用户可见通知带能力差异 | GAP | `fallback_notice.py` 只报「切到哪个模型 + 什么原因」，不报窗口/工具语义差异 |
| B6 候选筛选拒绝接不住的目标 | GAP | 候选筛选只查凭据耗尽/后端同一性/entitlement |

### 能力对等矩阵（本机实际配置）

```
primary  MiniMax-M3.1-Flash  ctx=1,000,000  family=openai
fallback DeepSeek-Flash      ctx=1,000,000  family=anthropic   ← 端点族切换
fallback MiniMax-M4          ctx=1,000,000  family=anthropic   ← 端点族切换
```

**A3 端点族切换是本机最实的缺口**：主路由走 OpenAI 兼容 `/v1`，
两个 fallback 都走 `https://api.minimax.chat/anthropic`——**换模型 = 换 wire 协议**。

而 `tool_choice` 两族语义不同：
- OpenAI：`auto | required | none` + `parallel_tool_calls` 顶层开关
- Anthropic：`auto | any | tool | none`，**没有顶层并行开关**

`required` 在 Anthropic 侧**没有等价物**。翻译层要么丢掉它
（「模型必须调工具」悄悄变成「模型可以调工具」，**返回码还是 200**），要么 400。
B3 门禁不存在 = 没人检查这件事。

### 第二条独立的换模型通路

本机有**两条**互不相干的换模型路径，只查一条会漏：

1. **Hermes 原生 fallback 链** — `config.yaml` 的 `fallback_providers`，
   运行时按 429/2067 等错误切换。
2. **配额熔断器** — `~/.hermes/scripts/quota_circuit_breaker.py`，
   连续 2 轮判定配额耗尽 → 改写 `model.default` → **全站所有会话**跟着换。

熔断器这条更狠：它改的是全局默认模型，影响面是所有并发会话。
实测它的源码里**没有任何** context_window / max_tokens / capability 比较——
**只记模型名，不记能力差异**。

## 三层检查面

审计器分三个面，缺一面就漏一类问题：

| 面 | 查什么 | 方法 |
|---|---|---|
| **A 配置面** | 链路组成 + 能力对等矩阵 | 活体 config + Hermes 自己的 resolver |
| **B 运行时门禁面** | 六个门禁位是否存在 | **AST 调用图**（不是正则） |
| **C 熔断器面** | 第二条换模型通路 | 源码关键字 + aux/primary 窗口比较 |

## 审计器用法

```bash
# 审计本机安装
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-failover-capability-parity-2026/scripts/failover_capability_parity_audit.py

# 负控 + 变异测试（改审计器后必跑）
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-failover-capability-parity-2026/scripts/failover_capability_parity_audit.py --selftest

# 审计一份合成配置
... failover_capability_parity_audit.py --config /path/to/config.yaml

# JSON 输出
... failover_capability_parity_audit.py --json
```

退出码：`0` = 无发现，`1` = 有发现，`2` = harness 错误。

> **必须用 `~/.hermes/hermes-agent/.venv/bin/python`**，不是裸 `python3`——
> 审计器要 import Hermes 自己的 `agent.model_metadata` 做活体解析。

## 本轮自产 6 个真 bug（负控逼出来的，通用教训）

**这个审计器第一版报出的每个结论都是错的，全靠负控和变异测试抓出来。**
这些坑对所有「审计 Hermes 自身」的脚本通用：

### 1. `providers.custom.models` 是 list 不是 dict

本机 config 里 `providers.custom.models` 是**列表**（`[{id: ..., context_window: ...}]`），
而很多示例代码按 **dict** 解析。按 dict 解析会静默读到 **0 个模型** →
每个能力轴都变成「未声明」→ 审计器满屏假阳性。
**修法**：`absorb()` 同时处理两种形状。
> 通用教训：解析配置前先看真实结构，别照抄文档示例。

### 2. `Path.rglob()` 对文件路径返回空 → 静默 0 命中 → 假 GAP

第一版用 `grep_source(chat_file, ...)` 找 `_update_fallback_context_compressor`，
但 `chat_file` 是**文件**，不是目录，`rglob()` 直接返回空迭代器 →
0 命中 → 报「无此门禁」。**而它明明存在**，只是住在 `route_binding.py`。
> 通用教训：**「没找到」和「不在那儿」是两回事**，文件/目录路径必须分开处理。

### 3. 正则跨行匹配 docstring → 自信的假阳性

第一版的 B4 正则用了 `re.S`，结果匹配到
`"…preflight compression\njudged the history against the main model's window…fallback…"`——
一段**文档字符串散文**，报成「存在链路级 pre-flight」。
**修法**：改用 **AST**，只看 `ast.Call` 节点。docstring 里提到 ≠ 代码里调用。
> 通用教训：判断「某能力是否存在」，必须解析**语法树**而不是搜文本。

### 4. 门禁不在你以为的那个文件里

真实架构是**职责分离**的：
- `try_activate_fallback()`（`chat_completion_helpers.py`）决定**换谁**
- `bind_route_entry()`（`route_binding.py`）执行**换的动作**，并负责
  context / reasoning / extra_body 的重指

只盯前者 → 6 个门禁位里 5 个误报为 GAP。
**修法**：跨模块追调用方（`_module_callers`），把 swap 路径的符号集合并进来。

### 5. Hermes 的 256K「默认窗口」不是真实窗口

活体解析一个未知端点时，Hermes 返回 `DEFAULT_FALLBACK_CONTEXT = 256,000`，
并打印「Could not determine context length… falling back to 256,000」。
审计器把这个 **「我们不知道」** 当成真实窗口去比较 → 漏报或误报降级。
**修法**：用 Hermes 自己提供的 `agent.context_default_record.was_context_defaulted()`
识别「默认出来的值」，此时改用 config 里**声明的**窗口。
> 通用教训：**「查不到」必须和「查到了」分开**，默认回退值不是观测值。

### 6. 变异测试的 regex 改错了地方 → 变异无效 → 假失败

M3 变异本意是「把 aux 压缩路由指向小窗口模型」，但 regex 锚在 `auxiliary:` 上，
而 `auxiliary:` 后面**第一个键是 `approval:` 不是 `compression:`** →
变异落在了 approval 路由上 → C2 检查比较的是**没被改过的** compression 路由 → 找不到差异。
**修法**：锚到 `compression:` 这个键本身；并加一条断言「变异确实落在压缩路由上」。
> 通用教训：**变异测试本身要被断言**——「变异生效了吗」是独立的一层验证。

### 7. 同一个 finding 被报两次 → 计数虚高（本轮收口时抓到）

两个 fallback 目标共用同一个 `base_url`（本机 DeepSeek-Flash 与 MiniMax-M4
都走 `https://api.minimax.chat/anthropic`）→ 描述的是**同一次**端点族切换，
但逐行循环报了两条 **id 与 evidence 完全相同**的 finding。
真实安装跑出 9 条，其中 8 条唯一。

**修法**：
- A3（端点族切换）**按 (primary_base, fallback_base) 聚合**，一条 finding 里
  用 `targets=` 列出所有目标。
- A2（能力未声明）是**真的按模型**（每个模型自己的 metadata），所以保留逐行，
  但 evidence 必须带 `model=` 才唯一。

**修法之后**：真实安装 8 条 finding，与唯一问题数一致。

> 通用教训：**「finding 数」必须等于「唯一问题数」**，否则报告在刷屏。
> 一个把 1 个问题报成 2 条的审计器，会让人怀疑它整体不可信。

### 8. N6c 这条负控，一次抓到两个重复源

写「任何两条 finding 不得共享 id+evidence」这条通用负控时，
它先抓出 A3 重复（已修），修完再跑**又抓出 A2 重复**——
因为 A2 的 evidence 只带 `base_url` 不带 `model`，两个同端点的模型撞在一起。
**修法**：evidence 带 `model=`。

> 通用教训：**一条通用负控（不变量）比十条特制断言更值钱**——
> 它能同时覆盖你没想到的重复源。N6c 写完第一次就抓到 2 个 bug。

### 9. 收口旧脚本时，先验「它的结论还成立吗」

本轮收口的是**上一轮**（2026-12-30 08:00）留下的半成品：脚本能跑、SKILL.md 完整、
但**未部署、未入队列、未 commit**。
按 skill 的规则（"孤儿目录里躺着的半成品比重新开一个题更值钱"），
但**不能直接信它的结论**——本轮实测发现它的 finding 数就是错的（9 应为 8）。
**修法**：收口时把脚本当**待审代码**，跑一遍负控 → 改 → 重跑 → 再收口。

> 通用教训：**半成品是原料，不是成品**。收口 = 复核 + 修复 + 再收口，不是 `git add`。

## 给「换模型」类机制的通用清单

任何 agent runtime 只要存在「中途换模型」，就必须回答这 6 个问题：

1. **窗口**：目标模型的上下文窗口 ≥ 当前会话已用的吗？
   变小 → 要么拒绝切换，要么先压缩，**不能默默换**。
   （Claude Code 的做法：拒绝换到窗口更小的模型，
   「The fallback model must have a context window at least as large as the session's」）
2. **输出预算**：`max_tokens` 是按模型变的预留值，换模型不重算 =
   用旧模型的预留去请求新模型。
3. **工具语义**：`tool_choice` / `parallel_tool_calls` 两族不等价。
   Anthropic 新模型（Opus 5.6 / 5.5、Sonnet 5.6 / 5.5、Fable 5.2 / 5.1、
   Mythos 5.2 / 5.1）**不支持 forced tool use**，
   发 `{"type":"any"}` 或 `{"type":"tool","name":...}` 直接 400
   （`tool_choice: type "tool" and "any" are not supported for this model.`，
   token counting 端点同样 400）。替代做法：`auto` + strict tool use
   （`"strict": true`）保证 schema 合法，**并在 prompt 里点名要用哪个工具**
   ——因为 `auto` 不保证一定调工具，必须回来检查有没有 `tool_use` 块。
   Anthropic 自己的规则：**「The request must be valid as a direct request to
   every model named.」**——链上任何一环接不住就提前拒，不要等运行时。
   （注意：Anthropic 服务端 fallback 可以按次覆盖 `thinking`/`max_tokens`/
   `output_config`/`speed`，但 **`tool_choice` 不在可覆盖清单里** → 强制工具调用
   必须在**每个**目标上都合法。）
4. **不透明状态**：Gemini 3 要求把 thought signature 原样传回，
   换成别家模型时这字段要么丢要么变非法 ID。
   Mistral：tokenizer **v3–v11** 要求工具调用 ID 匹配 `^[a-zA-Z0-9]{9}$`
   （9 位字母数字；v13 放宽为「非空且不为字面量 `null`」）。
   → 换模型时旧模型写的 ID 格式可能直接被目标拒。
5. **历史继承**：新模型接手的是旧模型写的工具调用。工具调用 ID 格式各家不同。
6. **切换时机**：**在 turn 边界切，不要在工具循环中切**。

### 失败分类：哪些错误该切，哪些不该

| 错误 | 处理 |
|---|---|
| 429 / 5xx / 超时 | 退避后**切** |
| 401 / 403 | **不切**——配置坏了，切了也白切 |
| 400（上下文超长） | **不切**——先压缩或修请求 |
| 内容策略拒绝 | **不静默切**——合规风险 |
| 工具调用 JSON 解析失败 | 重试一次，再降级 |

原则：**环境类错误切，内容类错误不切。** 把 400 塞进 fallback 链 =
让三个供应商为同一个错误付三次钱。

## 来源

- ContinuityBench (arXiv:2607.15899) — 状态化故障转移，CPR/CLO 两个指标；
  朴素无状态故障转移的上下文保留率**接近 0%**
- When Errors Become Narratives (arXiv:2606.14589) — 生产 agent runtime 的静默失败五分类；
  **fail-plausible**：错误信号没消失，是被叙述成了合理输出
- Tool calls across a fallback chain (llm4agents.com, 2026-10-05) —
  四家 provider 的 tool-control 方言对照表；「Never downgrade silently」
- Claude Code 模型配置文档 — 「fallback model must have a context window at
  least as large as the session's」
- Anthropic Claude API primer + Claude API errors 页 — forced tool use 被拒模型名单
  （Fable 5.2/5.1、Mythos 5.2/5.1、Opus 5.6/5.5、Sonnet 5.6/5.5）与
  `auto` + strict tool use 的替代方案
- mistral-common `protocol/instruct/validator.py` — 工具调用 ID 规则：
  v3–v11 `^[a-zA-Z0-9]{9}$`，v13 放宽为非空且不为 `null`
- AI Agent Model Fallback Chain 2026 (ainomam.com) — 错误分类表、链路排序、能力对齐四项
- OpenClaw model failover 文档 — contextHandoff.windowShare（8%）
- Gemini 3 thought signatures — 各家 tool-control 与 ID 规则的一手来源

## 诚实边界

- 本机实测只覆盖 **Hermes v1.1.2 自带的 fallback 链 + 自建配额熔断器**。
  没测过「换到不支持 forced tool use 的 Anthropic 新模型」的真实 400 路径
  （本机没有 Anthropic 凭据）——**该结论来自官方文档，不是本机实测**。
- A3 端点族切换判定基于 base_url 路径（`/anthropic` vs `/v1`），
  用 Hermes 自己的 `is_actual_route()` 交叉验证过；但
  `is_actual_route()` 对两个 URL **都返回 False**，说明它判的是「自有路由」而非
  「协议族」，所以端点族判定用的是 URL 模式匹配 + 协议文档，**不是运行时观测**。
- B2/B3/B4/B5/B6 五个 GAP 是**源码级**结论（AST 调用图），
  不是我实测触发过一次降级。**没触发的门禁缺口**是「存在漏洞」而非「已造成损失」。
- 上下文窗口在本机两条 fallback 路径上**恰好一致**（都是 1M），
  所以 A1（窗口降级）在本机**当前不触发**——它是**配置风险**，不是**现存故障**。
  审计器保留它，是因为换一台机器/换一次配置就会触发。
