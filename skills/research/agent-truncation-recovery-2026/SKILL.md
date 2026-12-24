---
name: agent-truncation-recovery-2026
description: 输出截断恢复层 — finish_reason=length / 工具调用被切断后的恢复策略，含本机 5 项实测缺口
trigger: 响应被截断/输出长度上限/工具参数被切断/truncated tool call/finish_reason=length/Response truncated/max_tokens 提升/重试无效
version: "1.0"
author: saber
tags: [agent, truncation, recovery, finish-reason, tool-calls, reliability]
related_skills: [agent-tool-arg-repair-2026, agent-tool-effect-semantics-2026, agent-failure-attribution-2026, agent-runtime-guardrails]
---

# 输出截断恢复层（2026）

## When to Use

- 模型回复被输出上限切断（`finish_reason='length'`），尤其是**工具调用参数被切断**
- 转述出现 `Response truncated due to output length limit` / `refusing to execute incomplete tool arguments`
- 一个长 `write_file` / 大 JSON 参数的任务反复失败、每次重试都超限
- 想知道「重试」到底有没有用（多数情况**没用**——见下文 §三）
- 设计截断检测、重试预算、或给模型的「写小一点」提示

## When NOT to Use

- 工具**本身**失败（超时/401/文件不存在）→ 那是执行层，见 `agent-failure-attribution-2026`
- 参数形状错但 JSON **完整**（类型/enum/缺字段）→ 那是参数层，见 `agent-tool-arg-repair-2026`
- 上下文窗口装不下 → 那是压缩层（见 `agent-context-compression-policy`）

---

## 一、这个平面是什么

Agent 的失败有一个**特别安静**的类别：模型没答错、工具也没崩，而是**回复被切断了**。

```
模型输出被上限切断
   │
   ├─ 切在正文中间   → 文本续写（最多 4 次 nudge）
   ├─ 切在工具参数中间 → 参数是非法 JSON，**这才是本技能**
   └─ 切在思考里     → thinking budget 耗尽
```

2026 年上半年这个平面在别处被反复发现，但**在本机 114 个队列主题 + 474 个干净技能文档里
关键词命中数为 0**（`truncated tool call` / `truncation recovery` / `output length limit` /
`turn_truncation` / `boosted_output_cap` 全部 0 命中）。

它之所以重要，是因为**这一层的失败不产生错误码**：
工具没有抛异常，测试全绿，只有任务没做完。

---

## 二、四个不同的失败类（别混为一谈）

`finish_reason` 不是唯一判据。Hermes 里同一个"截断"有**四条互不相同的路径**：

| 判据 | 含义 | 本机代码位置 |
|---|---|---|
| `finish_reason == 'length'` | **真的**撞到输出上限 | `agent/turn_response_check.py::_derive_finish_reason` |
| 参数 JSON 不完整（不以 `}`/`]` 结尾）且 `finish_reason != 'length'` | **路由器把 length 改写成了 tool_calls**（#91717），实际是上游截断 | `agent/turn_tool_validation.py` |
| 流干净地结束但**没有** finish_reason | 服务端/代理**关闭了流**，不是输出上限 | `agent/chat_completion_helpers.py`（`_clean_eof`） |
| 工具参数是合法 JSON，但内嵌代码语法不完整 | 压缩预览被模型当原文回放 | 无（本机 **GAP**） |

**关键区分**：第三种**不是**输出上限。Hermes 在 `chat_completion_helpers.py` 里专门处理了这一点
——若 `has_truncated_tool_args` 且 `finish_reason is None`，它**不**盖上 `length` 戳，
而是记 clean EOF。注释写得很直白：

> "Partial args WITH finish_reason='length' is a real output cap; with NONE the upstream
> dropped mid tool-call, and stamping 'length' burns 3 useless retries."

**可移植结论**：**先判"是不是长度上限"，再决定重试策略**。判错方向的代价是烧掉整轮预算。

---

## 三、2026 年的硬结论：重试常常是空转

### 结论 1：同样的重试不会变好

Hermes issue #20975 的原始描述：

> The second attempt is identical to the first — no new information is given to the model,
> so it almost always truncates again for the same reason (tool call arguments too large).

修复方向是**第二次重试注入「写小一点」提示**（用更简洁的参数，或把大内容拆成多次写），
而不是原样重发。PR #27364 是三者中最好的一个，但**尚未合入**。

### 结论 2：重试预算不涨 = 重试必然无效

Hermes issue #105771 指出原实现里
`_tc_boost_cap = max(32768, _tc_requested_cap or 0)`：
只要配置的 `max_tokens >= 32768`，**每次重试都跑在同一个天花板上**。
作者的评价：

> "The retries cannot succeed by construction; they only cost four full generations."

### 结论 3：把坏参数回灌进历史 = 后续请求全部失败

Singularity-Bench（arXiv:2611.16591）在 SWE-bench 上比较了多个 harness：

> DeepSeek + Codex's most damaging defect is in handling truncated tool calls. When a driver's
> reply reaches the output-token limit in the middle of a tool call, the harness correctly
> refuses to execute the call **but echoes its invalid argument string back into the
> conversation**. The provider then rejects every later request with HTTP 400, and because
> the history never changes, **every retry fails**.

并且（Singularity-Bench 同一篇）：

> DeepSeek + Claude Code **truncates historical tool-call arguments as strings**, producing
> invalid JSON that causes subsequent provider requests to fail.

> Opus 5.5 maintains valid JSON when storing or compacting tool-call arguments.

**可移植结论**：**截断的工具参数绝不能进历史**。要么丢弃整轮，要么只保留「有损但合法」的摘要。

### 结论 4：静默截断是一种可测量的故障类型

AgentChaos（arXiv:2608.06790）把失败分成三档：
**Aborted**（停了）/ **Reported**（告诉用户出事了）/ **Silent**（看着像对的，其实错）。
它明确把 `finish_reason='length'` 列为需要结构化记录的信号：

> Agent frameworks should log structured metadata for each LLM API call, including
> token usage relative to the limit, finish_reason, and response length, to make
> truncation detectable during later analysis.

AgentChaosBench（arXiv:2608.14680 / TRUST '26）进一步量到：
**单条 trace 上，连 frontier 模型（DeepSeek-v4-pro）的故障类型 top-1 准确率也只有 24.8%**，
定位准确率 31%，类型+位置联合只有 8–22%。而**上下文溢出**这一类，
有配对参考轨迹时召回能提升 **55 个百分点**。

> 可移植结论：**截断是"看起来最像成功"的一类故障**。单看最终答案永远发现不了；
> 必须从 telemetry 的 `finish_reason` + token 占比去看。

### 结论 5：预算翻倍对"思考耗尽"型截断无效

AgentChaosBench §5 实测："These are truncations (finish reason *length*) in which a
reasoning model exhausts its output budget mid-deliberation; we show that **doubling the
budget leaves the accuracies unchanged**, so they are not an artifact of the budget."

> 可移植结论：**先分型再决定要不要加预算**。
> "参数太大"→ 加预算 + 教它写小；"思考烧光"→ 加预算没用，要降 reasoning effort。

---

## 四、本机实测：Hermes v1.1.0 的 5 项缺口

审计脚本（可直接跑）：
`scripts/truncation_plane_audit.py`（见文末「落地脚本」）

本机 `~/.hermes/hermes-agent` **v1.1.0**（commit `064c0c9df2`）实测 **0 ENFORCED / 5 GAP**。
Hermes 在这一层**做得对**的部分先说清楚（别重复造）：

- ✅ **流式路径有界重试**：`turn_truncation.py` 的 `st.truncated_tool_call_retries < 4`
- ✅ **max_tokens 会提升**：`boosted_output_cap()` = `base·2ⁿ`，上限 `max(32768, anchor×2)`
- ✅ **模型上限已知时不再往上顶**：`_model_output_limit()` 能挡住 provider 400（#79715）
- ✅ **区分 clean EOF 与输出上限**：`chat_completion_helpers.py` 不给无 finish_reason 的流盖 `length` 戳
- ✅ **路由器改写 length 的情形已有兜底**：`finish_reason != 'length'` 时用 `truncated_unreported` 文案（#91717）
- ✅ **参数被切断时不执行**：`turn_tool_validation.py` 明确"refusing to execute"

### GAP 清单（5 项，全部实测复现）

| # | 缺口 | 本机实测证据 | 2026 依据 |
|---|---|---|---|
| 1 | **流式 / 非流式恢复不对称** | `turn_tool_validation.py` 检测到参数被切断后走 `_partial_exit()` **直接结束这一轮**；流式路径（`turn_truncation.py`）却有 4 次有界重试。**同一缺陷、两个入口、相反结局** | #103969 Gap 1：「Same defect, two entry points, opposite outcomes」 |
| 2 | **重试不给模型任何新信息** | `turn_truncation.py` / `turn_tool_validation.py` 里**没有**任何"写小一点/拆开写"的提示词；重试就是原样重发 | #20975；PR #27364 |
| 3 | **max_tokens 提升可能是空转** | 本机 `config.yaml` `max_tokens: 16384`，实测 `boosted_output_cap()`：n=1→32768，**n=2/3/4 全部还是 32768**。`_model_output_limit()` 对 `chat_completions` + 非 Claude 模型返回 `None`，**没有模型天花板可挡** | #105771；本机实测 n=2..4 是 no-op |
| 4 | **放弃路径在日志里不可见** | `_partial_exit()` 的 docstring 自述「This path never reaches finalize_turn, so persist here.」；`turn_truncation.py` 里**没有** `Turn ended` 之类标记 → 崩掉的一轮和闲置的 agent 在日志里长得一样 | #105771 "the give-up path is log-blind" |
| 5 | **合法 JSON 但结构不完整的载荷直达解释器** | 全 `tools/*.py` grep `_python_source_errors` / `source_errors` = **0 命中**；`tools/code_kernel.py` 只有 `exec(compile(...))`，语法错在**执行时**才炸 | #103969 Gap 2 |

**GAP 1 的实际影响最大**：本机主模型走 `chat_completions`（非 Anthropic wire），
非流式返回的适配器路径正好落在硬停那一侧 —— 也就是**最容易被截断的那条路没有恢复**。

### 本机规模数据（state.db 实测，39402 条 assistant 行）

| 指标 | 数值 |
|---|---|
| assistant 行总数 | 39,402 |
| `finish_reason='tool_calls'` | 30,389 |
| `finish_reason='stop'` | 8,698 |
| `finish_reason='interrupted'` | 9 |
| `finish_reason='incomplete'` | 2 |
| **`finish_reason='length'`** | **0** |
| 含 Hermes 自身 invalid-JSON 报错的工具行 | 1（且是本轮自己写的代码文本，非真故障） |
| 历史中残留不可解析的 args 字符串 | **0**（说明本机目前**没有**发生 §三结论 3 的历史污染） |

**最诚实的一条读法**：`finish_reason='length'` **一条都没有**。
这说明本机的截断问题**不是以"长度超限"的面貌出现**——
它多半被路由器改写成了 `tool_calls`（正是 #91717 描述的情形），
或者根本没进 `messages` 表。所以 §三结论 3 的"历史污染"在本机**目前尚未发生**，
但 GAP 1/3 决定了**一旦发生就是不可恢复的**。

> **教训**：指标为零不等于没问题。本机之所以没出现历史污染，
> 是因为参数被切断时**整轮被丢弃**（GAP 1 的硬停副作用）——
> 修复 GAP 1 时**必须同时保证坏参数不进历史**，否则会把这个"零"变成非零。

---

## 五、五条可落地改进（按改造成本排序）

### 1. 补上"写小一点"提示（成本最低，收益最直接）

在 `_retry_truncated_tool_call` 的**第 2 次**重试前，向会话注入一条**不持久化**的提示：
"参数太长被截断了。请用更短的参数，或把大内容拆成多次写。"
**注意**：必须是 **role-safe 且不持久化**的——PR #27364 的评审明确要求
「role-safe non-persisted guidance」，因为持久化的合成 user 消息会破坏角色交替，
而**把坏参数写进历史**正是 §三结论 3 里最致命的那一步。

### 2. 提升前先比一次（消除空转重试）

在 `_retry_truncated_tool_call` 里，把新算出的 cap 和**上一次实际发出的** cap 比：
一样 → **立刻跳出重试循环**（不要烧第 2/3/4 次）。
本机这条收益最直接：`n=2..4` 全是 no-op，改完立刻省 3 次全量生成。

### 3. 让两条路径共用同一个恢复策略

把 `turn_tool_validation.py` 里那个「参数被切断」的分支改为
**调用 `recover_from_truncation`**（和流式路径同一套），而不是 `_partial_exit` 硬停。
同时保留 #91717 的文案区分（`truncated` vs `truncated_unreported`）。

### 4. 放弃路径接回 finalize_turn

`_partial_exit` 现在**自己 persist 然后返回**，绕过了 `finalize_turn`。
把放弃路径接回 finalizer（并留一个 turn-end 标记），
「崩掉的一轮」在日志里才会和「闲置的 agent」区分开。

### 5. 执行前做结构完整性检查

工具参数**是合法 JSON** 但内嵌代码语法不完整（典型的：模型把压缩预览
`...[truncated]` 当原文回放）时，应该在执行前用 `ast.parse` 挡掉，
并给出「收到 N 字符，在第 M 列不完整，请完整重发或拆成多次更小的调用」——
**而不是**让 `compile()` 在解释器里抛裸 traceback。

---

## 六、和已有技能的分工（不要重复造）

| 技能 | 覆盖层 | 与本技能的区别 |
|---|---|---|
| `agent-tool-arg-repair-2026` | 参数**形状**错（缺字段/type/enum） | 本技能管参数**被切断**（JSON 根本不完整） |
| `agent-tool-effect-semantics-2026` | 副作用语义（幂等/破坏性/补偿） | 本技能管**输出边界**，不管副作用 |
| `agent-failure-attribution-2026` | 失败归因分层（harness/script/agent） | 本技能是**归因后的一个具体修复层** |
| `agent-runtime-guardrails` | 注入/越权/爆炸半径 | 本技能是**正常流程的输出上限**，不是攻击 |
| `agent-context-compression-policy` | 上下文**压缩** | 本技能管的是**输出**被切，不是**输入**装不下 |
| `agent-parallel-tool-economics-2026` | 并行工具调用的经济学 | 本技能管**单次调用被切** |

---

## 七、落地脚本

`scripts/truncation_plane_audit.py` — 直接对本机 `~/.hermes/hermes-agent` 真实代码审计。

```bash
# 审计（5 项，ENFORCED/GAP 判定）
python3 ~/.hermes/skills/research/agent-truncation-recovery-2026/scripts/truncation_plane_audit.py

# 自检（24 条断言，含 4 组反向对照）
python3 ~/.hermes/skills/research/agent-truncation-recovery-2026/scripts/truncation_plane_audit.py --self-test

# 机器可读
python3 ~/.hermes/skills/research/agent-truncation-recovery-2026/scripts/truncation_plane_audit.py --json
```

**审计器踩过的坑（写这类脚本必读）**：

1. **散文里的函数名 ≠ 调用**。`_partial_exit` 的 docstring 写着
   「This path never reaches finalize_turn」——只 grep `finalize_turn` 会把
   **这句说明**当成**真调用**，判出"已修复"的假象。必须匹配 `finalize_turn\s*\(`（带括号）。
2. **区域定位不能写死变量名**。真实代码是 `_truncated = any(`，
   但改过后的代码可能是 `truncated = any(`——正则要能吃下两种。
3. **反向对照必须真的能翻面**。本脚本第一版自测就抓出了**自己 3 个真 bug**
   （A 把两种写法都判 GAP、B 在空树上误判 ENFORCED、修复夹具因为变量名写死而翻不过来）。
   只跑真实安装的探测器**永远发现不了自己的 bug**。
4. **"没有提到 X"和"有提到 X"都不是结论**。检查要写成
   **对源码文本的谓词**，然后用「修好的夹具 / 空树 / 改名树」三组反例逼它翻面。

---

## 八、来源

- Hermes issue **#103969** — Incomplete tool-call payloads：非流式路径硬停 vs 流式重试（不对称）；合法 JSON 但内嵌代码不完整直达解释器
- Hermes issue **#20975** — 第二次重试应注入 concise-args 提示而非放弃（PR #21030 / #21093 / #27364，#27364 为最佳基座，**尚未合入**）
- Hermes issue **#105771** — max_tokens 提升被 cap 住 → 重试是 no-op；放弃路径在 agent.log 里不可见
- arXiv:2608.06790 — **AgentChaos**：chaos engineering for agent systems；Aborted / Reported / **Silent** 三分法；要求结构化记录 `finish_reason` + token 占比
- arXiv:2608.14680 — **AgentChaosBench**（TRUST '26, ACM）：275 条 trace / 10 类故障；单 trace 故障类型 top-1 最高 24.8%（DeepSeek-v4-pro），定位 31%，联合 8–22%；配对参考使 context-overflow 召回 +55pp；**预算翻倍对思考耗尽型截断准确率无变化**
- arXiv:2611.16591 — **Singularity-Bench**：harness 对比；截断的坏参数回灌历史 → 后续请求 HTTP 400 且每次重试都失败；Opus 5.5 保持历史中工具参数为合法 JSON
- 本机：`~/.hermes/hermes-agent` v1.1.0（commit `064c0c9df2`）的
  `agent/turn_truncation.py`、`agent/turn_tool_validation.py`、`agent/chat_completion_helpers.py`、
  `agent/turn_failure_copy.py`、`agent/turn_response_check.py`、`tools/code_kernel.py`、
  `~/.hermes/config.yaml`（`max_tokens: 16384`）、`~/.hermes/state.db`（39,402 条 assistant 行实测）
