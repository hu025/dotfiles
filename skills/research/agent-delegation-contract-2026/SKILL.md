---
name: agent-delegation-contract-2026
description: 委派边界的输入侧契约——子agent被告知做什么/不做什么、作用域收窄、阶段门禁与交接记录的可验证设计。Use when designing, reviewing, or debugging multi-agent delegation boundaries, handoff contracts, phase gates, or shared-contract ownership.
license: MIT
metadata:
  author: saber
  version: "1.0"
  created: "2026-12-26"
---

# 委派契约（输入侧）—— 委派边界的另一半

## When to Use This Skill

- 设计多 agent 编排：父 agent 要把活派给子 agent 时
- 审查「子 agent 到底被允许做什么」：作用域、禁区、验证义务
- 排查「子 agent 越界了但没人发现」类问题
- 需要把多步作业拆成有门禁的阶段，而不是「上一步返回了就跑下一步」

## When NOT to Use This Skill

- 已有 `agent-capability-scoping-2026` 覆盖了**工具级**最小权限（child 能用哪些 TOOL）。本技能覆盖**输入侧内容**：子 agent 被告知什么、以及边界如何被记录与验证。两者是**正交**平面，不要混为一谈。
- 单 agent 作业（没有委派边界就没有契约问题）
- 已有 `agent-orchestration/blackboard-shared-state` 覆盖**基质选择**（共享状态 vs 消息传递）。本技能不重复基质，只管边界契约。

---

## 核心论点：输出侧有契约，输入侧没有

Hermes 的 `delegate_task` 有一个真正的机器可检契约——**输出侧**：

```
output_schema: JSON Schema this child's final answer must validate against
               (told to the child up front; parent validates with one bounded
               correction retry; result gains schema_valid, plus schema_errors
               on failure)
```

父 agent 声明 schema → 子 agent 开跑前就被告知契约 → 父 agent 校验 → 失败给一次有界纠正重试。**这一侧是闭环的。**

输入侧完全不是。委派提示是一个**散文字符串**：

```
goal:    What this subagent should accomplish. Be specific and self-contained.
context: Background THIS child needs: file paths, error messages, constraints.
```

真正决定子 agent 行为的那些东西——**它能碰哪些文件、它不许碰什么、它报完工前必须验证什么、它要交回什么**——全都只存在于运行时不回读的散文里。

> **一句话**：本机 Hermes 会**机器校验子 agent「交回什么」，但不会校验子 agent「被允许做什么」。**

---

## 本机实测（hermes-agent v1.1.0，2026-12-26）

审计脚本 `scripts/delegation_contract_audit.py`，读真实安装源码 + 真实 `state.db`。

### 5 个平面，5/5 都有缺口

| 平面 | 判定 | 实测依据 |
|---|---|---|
| 输入契约字段 | **ABSENT** | 有 `output_schema`，无 `allowed_paths`/`forbidden_paths`/`scope`/`verification` 任何一个字段 |
| 作用域收窄 | **PARTIAL** | 工具级收窄已强制（`DELEGATE_BLOCKED_TOOLS` + `_resolve_child_toolsets`），但**没有路径级收窄**——能给子 agent 更少的工具，永远给不了更小的操作范围 |
| 声明 vs 实际 | **INFORMATIONAL** | 只强制**工具**边界；没有任何东西比对「子 agent 被告知的 scope」与「它实际动过的文件」 |
| 边界持久记录 | **INFORMATIONAL** | `dispatch_receipts` 只存 payload 的**摘要**（源码原话：*a digest of the spawn payload ... never stored raw*）。摘要能证明「重发时是同一份 payload」，但**记不下当时到底承诺了什么 scope** |
| 阶段间门禁 | **PARTIAL** | 运行时里有 stage/gate 词汇（3 个文件），但没有机器可检的门禁产物，也没有「多步委派作业的阶段门」 |

### 真实委派提示长什么样（39 次真实委派，n=39）

| 提示里带的东西 | 命中率 |
|---|---|
| scope / 禁区（forbidden / 不要改 / must not touch） | **2.6%**（1/39） |
| 路径白名单（glob / allowed_paths） | **0%** |
| 完工前验证义务（verify / checklist / 检查清单） | **0%** |
| 交接记录（handoff log / 交接） | **0%** |
| 阶段 / 门禁（phase / gate / 门禁） | **0%** |
| 契约归属（contract owner / shared contract） | **0%** |

平均提示长度 916 字符。这 916 字符里，**约束子 agent 行为的内容占了约 1/39**。

> ⚠️ 这 2.6% 不是「有的父 agent 写得好」——那唯一 1 例是小说项目的「需要修改的文件：chapters/第06章.txt 和 chapters/第07章.txt」，属于**顺带列了要改的文件**，不是**声明了不许改什么**。真正的「禁区声明」在本机 39 次委派里是 **0 次**。

### 读法要小心

- `state.db` 里 `parent_session_id` 有 **34** 条，但只有 `source='subagent'` 的 **39** 条是真委派——其余是平台会话 fork（微信/QQ 换号续接）。**用 `parent_session_id` 当委派数会多算。**
- `tool_calls LIKE '%delegate_task%'` 命中 67 行，但只有 16 行真的解析得出 `delegate_task` 调用（其余行的 `tool_calls` 里混着别的工具名）。**用 LIKE 直接数会多算 4 倍。**
- 中文提示必须用中文正则单独测（`不得/严禁/禁止/必须/务必`），英文正则（forbidden/scope）在本机主力语言上是**空操作**。

---

## 可移植的设计规则

### 规则 1：输入侧契约要和输出侧契约对称

输出侧已有 `output_schema`，输入侧就该有等价的 `input_contract`：

```json
{
  "scope": {"allowed_paths": ["chapters/第0*.txt"], "read_only_paths": ["story/"]},
  "forbidden_paths": ["chapters/第0[1-5]章.txt", ".git/**"],
  "verification": {"must_run": ["scripts/chapter_structure_audit.py"], "must_pass": true},
  "deliverables": ["chapters/第06章.txt", "chapters/第07章.txt"]
}
```

要点：**scope + forbidden + verification 三者必须同时存在才算契约**。少一个就是「部分覆盖」，因为只给 allowed_paths 的父 agent 不知道该守什么边界，只给 forbidden 的父 agent 不知道该做什么。

### 规则 2：收窄必须是「范围」的，不只是「工具」的

工具级收窄（不给 terminal）防的是**能力**。范围级收窄（只准改 chapters/第06章.txt）防的是**越界**。二者不可互相替代：

> 一个拿到了 terminal 的子 agent，它的危险不来自工具集，而来自**它被告知的那个宽泛 scope**。

路径收窄优先用**路径字面量**而非 glob——glob 需要 glob 展开器（本机 shell 变量展开的 glob 只在当前目录生效），路径字面量可以直接比对。

### 规则 3：声明 vs 实际要有比对，且比对要能失败

判定式是三段，不是两段：

```
declared_scope ∩ actual_touched ⊆ allowed_scope
```

只写 `allowed_scope` 是**声明式**的，没有比对就是**装饰**。审计器因此要求：声明侧词 + 实际侧词（touched/written/accessed）+ 比对动词，三者同窗出现才算 ENFORCED。

**比对必须能失败**：子 agent 改了禁区文件时，父 agent 要拿到明确的 `scope_violation`，而不是一句「已完成」。

### 规则 4：边界记录要存**原文**，不是摘要

`dispatch_receipts` 的摘要设计对**幂等**是对的（重发判定 = 同一份 payload）。但它回答不了「当时承诺了什么」。

> 摘要证明「还是那份」，不证明「那份是什么」。**做幂等用摘要，做审计要存原文**——两者是不同的记录，可以并存。

### 规则 5：阶段门禁要机器可检，不能是流程约定

```
阶段 N 的工具调用返回  ≠  阶段 N 通过
```

「上一步返回了就跑下一步」是**流水线**，不是**门禁**。门禁需要一个可判定的产物（gate.json / 检查清单 / 断言），未通过就**不得进入下一阶段**。本机小说项目已经有这个模式的雏形（`scripts/chapter_structure_audit.py` 必须 ALL PASS 才许进草稿箱），但那是**单作业内的**门禁，**委派边界上**没有。

### 规则 6：共享契约必须有单一归属

多个 agent 改同一份契约（schema / 台账 / API 定义）时，先指定**唯一 owner**，其余方**import 不 redefine**。契约中途要改，必须**串行化**并**重跑相关门禁**。这是多 agent 冲突最高的资产。

---

## 与既有技能的分工

| 技能 | 管的平面 |
|---|---|
| `agent-capability-scoping-2026` | **工具级**最小权限（child 能用哪些 TOOL、ambient authority、escalation ceiling） |
| `agent-orchestration/blackboard-shared-state` | **基质选择**（共享状态 vs 消息传递）与状态分层 |
| `agent-tool-arg-repair-2026` | **工具参数形状**（schema 拒绝 → 结构化反馈 → 有界修复） |
| `agent-truncation-recovery-2026` | **输出截断**（finish_reason=length / 工具调用被切断） |
| **`agent-delegation-contract-2026`（本技能）** | **输入侧契约**：scope / 禁区 / 验证义务 / 阶段门禁 / 边界记录 / 契约归属 |

---

## 审计脚本

```bash
# 默认探测本机安装
python3 scripts/delegation_contract_audit.py

# JSON 输出
python3 scripts/delegation_contract_audit.py --json

# 自检（合成安装 + 真实安装双路验证）
python3 scripts/test_delegation_contract_audit.py
```

退出码：`0` = 全部 ENFORCED；`1` = 有缺口；`2` = 找不到安装。

**脚本自身经过正反两路验证**（`test_delegation_contract_audit.py`，10 条断言全过）：
- 合成一个「五个平面都实现了」的假安装 → 必须全报 ENFORCED
- 真实安装 → 必须仍报缺口（防橡皮图章）
- 真实安装的 `local_evidence.delegations` 必须 == 39

> 合成安装当场暴露了审计器 **3 个真 bug**：`scope` 正则要求 `{` 导致单字段被判 PARTIAL、`declared-vs-allowed` 只看两侧没要求比对动词、`boundary-record` 的正则里引号写错导致永远匹配不上。**只跑真实安装永远发现不了这 3 个 bug。**

---

## 落地建议（给本机 Hermes，按成本排序）

1. **零成本**：父 agent 在写 `delegate_task` 时，**把 scope/禁区/验证义务显式写进 `context`**，用固定小节标题（`## 作用域` / `## 禁止触碰` / `## 完工前必须验证`）。不改运行时也能拿到 60% 的收益——本机 2.6% 的基线说明现状远低于这个。
2. **低成本**：给 `delegate_task` 的 task 项加一个 `input_contract` 字段（结构同上），先只**记录**不强制。记录本身就是审计资产。
3. **中成本**：在父 agent 收结果时，用子 agent 的 tool receipts（`receipts.py` 已经记了每个 terminal 调用的命令与退出码）**比对**实际触碰的路径 vs 声明的 scope，越界就报 `scope_violation` 而不是接受。
4. **高成本**：多步委派作业加阶段门禁产物（gate.json / 断言），未通过不得进入下一阶段。

---

## 来源

- https://github.com/PeterOla/agentic-workflow-orchestra （本队列主题；2 stars，MIT；2026-10-22 两次尝试因仓库不可达被跳过，2026-12-26 第 3 次尝试时仓库已可访问）
  - 五阶段模型（Plan → Skeleton → **CONTRACT GATE** → Core Flow → **INTEGRATION GATE** → Expand → **PRODUCTION GATE** → Ship）
  - 共享契约单一归属规则、并行安全判定树、交接日志与启动清单
- https://safeguard.sh/resources/blog/multi-agent-orchestration-patterns-explained-orchestrator-workers-handoffs-and-shared-state （2026-10-24）
  - 「每一次交接都要有校验过的契约」「自然语言来自另一个 agent 的是**输入，不是指令**」
  - 交接日志记录应含：run ID / 源 agent / 目标 agent / 原因 / payload 摘要 / 校验结果 / 审批决定与审批人
  - 1,600+ 标注 trace / 7 框架 / 14 种失败模式
  - Anthropic 多 agent 研究系统：token 约 4×（单 agent 对话）、多 agent 约 15×
- https://datatracker.ietf.org/doc/draft-sato-soos-aop/02/ （Agent Orchestration Protocol I-D，2026-09-04）
  - **Expected Outcome Declaration (EOD)** = 委派前的预承诺结构；每个子目标一个
  - **收窄属性**：子 agent 收到的 scope 必须是父 agent scope 的子集，且必须在 **kernel 层**强制，不能只在应用层
  - Mission Plan SO = 子目标 DAG（SEQUENTIAL / PARALLEL / CONDITIONAL）
  - 风险条目：Hub 破坏爆炸半径 / 递归 spawn 深度限制绕过 / **EOD scope inflation across delegation**（委派链上 scope 逐级膨胀）/ standing plan 劫持
- https://strandsagents.com/latest/documentation/docs/user-guide/concepts/multi-agent/multi-agent-patterns/ （AWS）
  - `BeforeNodeCallEvent` 在每个节点前触发 → 一次回调即记录全部 handoff
  - `event.interrupt(...)` 在高影响节点前暂停编排器等人审批
- 本机源码：`~/.hermes/hermes-agent/tools/delegate_task_tool.py`、`agent/subagents/{toolsets,receipts,dispatch_receipts,spawn}.py`
