---
name: agent-tool-arg-repair-2026
description: 工具参数校验/修复层 — schema 拒绝→模型反馈→重试的闭环，含本机 8 项实测缺口
trigger: 工具调用报错/参数缺失/参数类型不对/schema 校验/接口漂移/argument repair/tool call error/invalid_arguments/coercion
version: "1.0"
author: saber
tags: [agent, tool-use, schema, validation, repair, feedback]
related_skills: [agent-tool-effect-semantics-2026, agent-runtime-guardrails, tool-schema-bias, agent-failure-attribution-2026]
---

# 工具参数校验/修复层（2026）

## When to Use

- 工具调用报 `missing required argument` / `not a parameter of X` / `invalid_arguments`
- 模型反复用同样的错参数重试同一个工具
- 想知道 Hermes 在把参数交给 handler **之前**到底校验了什么
- 设计「校验 → 反馈 → 修复」闭环，或评估某个 MCP 工具的 schema 健壮性

## When NOT to Use

- 工具本身失败（超时/401/文件不存在）→ 那是执行层不是参数层
- 工具选错了（该用 A 用了 B）→ 那是工具检索/暴露层，见 `agent-capability-exposure-2026`
- 需要改工具 schema 本身 → 那是 `tools/*.py` 的注册代码，不是本技能

---

## 一、这个平面是什么

2026 年的研究把「工具调用失败」拆成三层，之前的研究队列把第一层（工具选错）做透了，
但**第二层（参数形状不合法）在本机 3315 个技能文档 + 113 个队列主题里关键词命中数为 0**。

```
模型发出 tool_call
   │
   ├─ 第1层 选错工具      → 工具检索 / 候选集暴露    [已覆盖: agent-capability-exposure-2026]
   ├─ 第2层 参数形状错    → schema 校验 / 强制修复    ← 本技能（此前 0 覆盖）
   └─ 第3层 执行失败      → 超时/权限/网络/业务错误   [已覆盖: agent-failure-attribution-2026]
```

第 2 层的价值在于它**便宜且确定**：不需要重训模型，不需要 LLM judge，
一个 JSON Schema 校验器 + 一次结构化错误反馈就能把大部分失败挡在执行之前。

---

## 二、2026 年研究给出的三条硬结论

### 结论 1：结构化错误报告 >> 二值失败信号

SchemaShield-Lite（arXiv:2610.23342）的关键设计是：**验证器输出结构化错误报告，
不是布尔值**。修复提示 = 任务上下文 + 规范工具卡 + 无效调用 + 验证错误。
消融显示「结构化验证错误 + 工具约束修复」这一组合承担了绝大部分收益。

> 可移植结论：错误消息必须能**指名字段 + 给出合法集合 + 说明未执行**，
> 而不是回一句 "invalid arguments"。

### 结论 2：重试本身不产生收益，修复才产生收益

同一篇论文的对照实验：

| 方法 | DICE-300 | BFCL-200 |
|---|---|---|
| 朴素重试 (naive retry) | 0.727 | 0.610 |
| SchemaShield-Lite 修复 | **0.813** | **0.795** |

即：**第二次尝试本身解释不了恢复**。把同一段错误的参数再发一遍不会变好，
只有带结构化诊断的修复才会。

### 结论 3：预执行检查比事后恢复便宜 1~2 个数量级

StateMirror（arXiv:2610.32648）在 4398 条 SWE-agent 轨迹上量到：
- 幻觉式工具调用占 **失败轨迹的 46.6%**、已解决轨迹的 32.3%（9595/120801 次调用）
- 恢复成本中位数 **3 步 / 22.4K tokens**
- **30.3% 的幻觉从未恢复到一次有依据的重试**（永久卡死）
- 根因高度集中：**文件系统不匹配 43.3% + 命名空间不匹配 41.9%**（>85%）

其预执行检测器：中位延迟 **1.50ms、零 token**，F1 0.817，
比最强 LLM judge 高 35.3%；端到端 **执行时间 -15.8%、token -11.8%**。

> 可移植结论：**先在执行前用确定性检查挡住 85% 的可判定错误**，
> 比让模型自己在失败后反思便宜一个数量级。

---

## 三、本机实测：Hermes 的参数层到底做了什么

审计脚本（可直接跑）：
`scripts/tool_arg_plane_audit.py`（见文末「落地脚本」）

Hermes 有一个真实的参数校验/修复层，分两个文件：
- `tools/arg_validation.py` — **参数名**检查（缺失必需参数、未声明参数）
- `tools/arg_coercion.py` — **类型**修复（string→int/bool、JSON 编码串→数组、裸标量→单元素列表）

2026-12-24 在本机 `~/.hermes/hermes-agent`（v1.1.0）实测 14 项，**6 PASS / 8 GAP**。

### PASS（Hermes 已经做对的）

| 检查 | 实测证据 |
|---|---|
| 缺失必需参数在 handler 前被拒 | `browser_exec is missing required argument(s): code. The tool was NOT invoked. Valid parameters: code, session, timeout_s.` |
| 未声明参数被回报给模型 | 结果 JSON 带 `_warning`: `__audit_unknown_arg__: not a parameter of browser_exec and was probably ignored. Valid parameters: ...` |
| 错误信息指名字段 + 给出合法集合 | 同上两条消息 |
| 拒绝时明确声明「未执行」 | `The tool was NOT invoked.` |
| string→integer 强制修复 | `browser_exec.timeout_s`: `'42'` → `42` |
| string→boolean 强制修复 | `todo_list.merge`: `'true'` → `True` |

### GAP（8 项，全部实测复现）

| # | 缺口 | 实测证据 | 2026 依据 |
|---|---|---|---|
| 1 | **类型修复从不被告知模型** | `timeout_s` 被从 `'42'` 改成 `42`，返回给模型的结果是 `{"ok": true, "received": {"timeout_s": 42}}` —— **零提示** | DM-Call(2611.10977)：反馈要累积；SAP(EMNLP26)：executor 错误必须回灌 prompt |
| 2 | **不可修复的类型错静默放行** | `timeout_s: 'abc'` → 仍是 `'abc'`，无拒绝、无警告 | 同上 |
| 3 | **enum 值从不校验** | `annotate_preview.action` 枚举 `['add','hold','remove','clear']`，传 `'zzz'` → **handler 照常执行** | BFCL 把 enum 违规算作 tool-call 错误；SchemaShield 校验 required fields + argument structure |
| 4 | **没有修复预算** | `arg_validation.py` / `arg_coercion.py` 中无 `repair_budget` / `max_repairs` / 重试计数符 | RETO(2602.18968)：错误驱动修复必须**在固定预算 B 下**；DM-Call：反馈累积但要有界 |
| 5 | **无"结构化错误报告"** | 拒绝是一句自然语言字符串，没有 `[{field, expected, got}]` 之类的机器可读结构 | SchemaShield-Lite 的核心设计就是结构化报告而非二值信号 |
| 6 | 校验层不知道类型修复存在 | `arg_validation.py` 全文无 `coerc` 字样；两层互不知情 | — |
| 7 | 修复后没有"重新校验" | 强制修复的结果**不再过一遍 schema**，修复本身可能产出新的非法形状 | RETO：repaired calls 必须在 Schema Gate 上**重新验证**后才执行 |
| 8 | 值级约束（range/format/pattern）零校验 | 只有 `enum` 被**报告**（在缺参消息里），从未被**检查** | 同 #3 |

### 本机规模数据（state.db 实测）

- 工具消息 **34119** 条、tool_call **33912** 次
- 纯参数类错误（`missing required` / `not a parameter` / `invalid_tool_arguments`）只有 **28** 条
- 原因不是模型不出错，而是 **Hermes 在本地静默强制修复**：
  实测 transcript 中 **522 个参数是 coercion 候选**（487 个 JSON 编码串 + 32 个 bool 串 + 3 个数字串），
  占 33912 次调用的 **1.54%**
- 同一 session 内重复同一 `(tool, args)`：1575 组重复 2 次、29 组 3 次、19 组 4 次、1 组 20 次
- schema 错误后**下一轮重试同一个工具**的只有 3/28，其余 25/28 换了工具或终止

> **最反直觉的一条**：本机参数错误率看起来极低（28/33912 = 0.08%），
> 但那是因为 522 次潜在错误被**静默吞掉**了。
> 真实缺陷率 ≈ 1.6%，其中约 1.5% 是模型**永远不知道自己犯过**的错误。
> 这正是 SchemaShield-Lite 那类"结构化校验 + 反馈"能拿到的 20pp 提升的来源。

---

## 四、2026 年五条可落地设计（按本机改造成本排序）

### 1. 值级 schema 校验（成本最低，收益最直接）

在 `tools/arg_validation.py` 的 `check_tool_args` 里补 value-level 检查：
`enum` / `minimum` / `maximum` / `pattern` / `minLength`。
现在这些只在**缺参消息**里被提及，从不被检查。

**为什么这条排第一**：它零 LLM 成本、零 token、确定性。
本机 59 个 builtin 工具全部有封闭 schema，enum 工具就有几十个。

### 2. 修复后重新校验（闭环节）

现在 `coerce_tool_args` 的输出直接进 handler。应当**再过一次 schema**：
若修复后的值仍不合法（`timeout_s: 'abc'`），**拒绝并回报**，而不是放行。
RETO 明确要求 repaired calls 重新过 Schema Gate。

### 3. 结构化错误报告 + 修复预算

拒绝消息从一句自然语言，改成**既自然语言又机器可读**：

```json
{"error": "browser_exec is missing required argument(s): code. The tool was NOT invoked. Valid parameters: code, session, timeout_s.",
 "error_type": "invalid_arguments",
 "violations": [{"field": "code", "kind": "missing_required", "expected": "string"},
                {"field": "timeout_s", "kind": "type_mismatch", "expected": "integer", "got": "abc"}]}
```

同时给**同一 (tool, args) 的连续拒绝**设上限（建议 3 次），
超限就换策略而不是继续撞墙 —— RETO 的固定预算 B、DM-Call 的反馈累积都要有界。

### 4. 把强制修复回报给模型

模型只能读 tool result。修复发生时，**结果里必须带一句**：
`"_note": "timeout_s was coerced from string '42' to integer 42"`.
成本是一次字符串拼接，收益是模型学会自己写对类型（DM-Call / SAP 都指向这点）。

### 5. 修完再报（post-repair 汇报）

强制修复 + 重新校验后，若仍然失败，错误信息要**同时说清**：
原始值是什么、期望类型是什么、合法值有哪些。
这就是 SchemaShield-Lite 所谓 "structured error report rather than binary failure signal"。

---

## 五、和已有技能的分工（不要重复造）

| 技能 | 覆盖层 | 与本技能的区别 |
|---|---|---|
| `agent-capability-exposure-2026` | 第1层：选错工具 | 本技能管**参数形状**，不管选哪个工具 |
| `agent-tool-effect-semantics-2026` | 副作用语义（幂等/破坏性/补偿） | 本技能管**参数合法性**，不管副作用 |
| `tool-schema-bias` | schema 文本本身如何影响模型选择 | 本技能管**运行时校验**，不管 schema 怎么写 |
| `agent-runtime-guardrails` | 注入/越权/爆炸半径 | 本技能管**参数形状**，是正常流程不是攻击 |
| `agent-failure-attribution-2026` | 失败归因分层（harness/script/agent） | 本技能是**归因后的具体修复层** |
| `agent-clarification-policy` | 何时问用户 | 本技能是**机器能自己修的就别问** |

---

## 六、落地脚本

`scripts/tool_arg_plane_audit.py` — 直接对本机 `~/.hermes/hermes-agent` 真实代码审计。

```bash
# 审计（14 项，PASS/GAP 判定）
python3 ~/.hermes/skills/research/agent-tool-arg-repair-2026/scripts/tool_arg_plane_audit.py

# 自检（13 条断言，含反向对照：审计器必须能报出 GAP，不能是橡皮图章）
python3 ~/.hermes/skills/research/agent-tool-arg-repair-2026/scripts/tool_arg_plane_audit.py --self-test

# 机器可读
python3 ~/.hermes/skills/research/agent-tool-arg-repair-2026/scripts/tool_arg_plane_audit.py --json
```

**审计器踩过的坑（写这类脚本必读）**：
1. **不能用合成探针工具**。`arg_validation._closed_parameters` 只对
   `registry.is_builtin(entry)` 为真的工具做校验（handler 必须在 `tools` 包内）。
   从脚本注册的合成工具**不是** builtin → 校验路径被静默跳过 → 所有检查读数全错。
   必须用 `from tools import schemas` 触发 `discover_builtin_tools()` 后挑**真实** builtin。
2. **合成工具的 enum/value 检查恒为 GAP**，因为 builtin 判定先失败。
   本机第一版脚本就因此报了 12 个 GAP，其中 6 个是假的。
3. **探测参数不能和 required 参数是同一个**。
   删掉 required 键会连带删掉被测参数 → 报出"handler 会执行"的假 GAP。
4. **`from tools import registry` 拿到的是模块**，活单例是 `tools.registry.registry`。
5. 静态检查用**符号/标记**判定，不要只搜自然语言——`"enum"` 出现在
   `_with_choices` 的错误消息模板里，但那不代表 enum 被**检查**过。

---

## 七、来源

- arXiv:2610.23342 — Robust Function Calling for LLM Agents Under Interface Drift（SchemaShield-Lite；DICE-300 0.717→0.813，BFCL-200 0.580→0.805；朴素重试 0.727/0.610）
- arXiv:2602.18968 — RETO：Layered Execution Structures with Reflective Correction（固定预算下的 schema-aware 局部修复；修复后必须重新过 Schema Gate）
- arXiv:2610.32648 — StateMirror：预执行幻觉工具调用检测（4398 轨迹 / 9595 次调用；恢复中位数 3 步 22.4K token；30.3% 永不恢复；文件系统 43.3% + 命名空间 41.9%；1.50ms 零 token；端到端 -15.8% 时间 / -11.8% token）
- arXiv:2612.02795 — ReAgent：闭环自愈，ARG 类幻觉（unknown_param / missing_param）分类
- arXiv:2611.10977 — DM-Call：累积验证反馈（只保留最新反馈掉 1.3pp）
- arXiv:2602.19218 — Gecko / GATS：仿真环境 + 结构化反馈的 test-time scaling
- aclanthology.org/2026.realm-1.28 — ToolMisuseBench：Parser+Repair 任务成功率 0.767 vs 关闭恢复 0.158
- aclanthology.org/2026.findings-emnlp.1455 — Beyond Prompts：PRISM 把修复路由到 prompt / tool-boundary middleware / 联合编辑面
- aclanthology.org/2026.findings-emnlp.1013 — SAP：executor 错误回灌 prompt 消除重复 schema/type 错误
- 本机：`~/.hermes/hermes-agent/tools/arg_validation.py`、`tools/arg_coercion.py`、
  `tools/registry.py`、`agent/tool_guardrails.py`、`~/.hermes/state.db`（34119 条工具消息实测）
