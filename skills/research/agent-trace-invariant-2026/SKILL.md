---
name: agent-trace-invariant-2026
description: 跨调用执行契约层 — 运行时自身在 trace 层面该留下什么证据（trace 完整性/调用收尾/拒绝无副作用/声明需证据）。含 2026 四篇论文(VIGIL/PoE/MCP不变量/验证即架构) + 轨迹级审计器(证据=state.db) + 25 项负控与变异测试 + 本机 500 session 实测。Use when auditing whether tool executions left an auditable trail, when a run's last tool call seems to have vanished, when an agent claims a file was written/saved but nothing touched it, or when designing runtime-level (not prompt-level) enforcement of skill boundaries.
trigger: 跨调用契约 / 执行契约 / trace 不变式 / 轨迹完整性 / trace completeness / 拒绝无副作用 / deny null effect / 声明无证据 / claim without evidence / 负空间 / negative space / 收尾调用 / 调用被切断 / orphan tool call / VIGIL / Proof of Execution / 执行即证明 / 审计证据链
version: "1.0"
author: saber
tags: [agent, runtime, audit, observability, security, invariants, cron]
related_skills: [agent-plan-adherence-2026, agent-observation-fidelity-2026, agent-termination-gate-2026, agent-tool-effect-semantics-2026, agent-capability-scoping-2026, agent-oracle-strength-2026]
---

# 跨调用执行契约层 (Trace Execution-Contract Layer)

## When to Use

- 想知道**运行时自身**在一次工具执行里留下了什么证据（不是 agent 说了什么）
- 怀疑某次运行的**最后一个工具调用被吞了**（进程被杀 / 超时 / 崩溃）
- agent 声称「文件已写好/已保存到 X」，但轨迹里没有任何调用碰过 X
- 守卫拒过一次的目标，之后又被成功改了 —— 运行时给了矛盾裁决
- 设计**运行时级**（而非 prompt 级）的技能边界强制

## When NOT to Use

- 想判 agent 有没有按**自己声明的计划**做 → 用 `agent-plan-adherence-2026`
- 想判工具结果**内容**有没有失真 → 用 `agent-observation-fidelity-2026`
- 想判 agent 有没有**提前停止/假完成** → 用 `agent-termination-gate-2026`
- 想判工具调用的**副作用语义**（幂等/补偿/回滚）→ 用 `agent-tool-effect-semantics-2026`
- 单步动作是否合法 → 那是 guardrail，不是跨调用契约

---

## 一、这个平面为什么是空白

2026-12-29 选题时用**关键词组**扫过：**队列面（91 个已完成主题）+ 文档面（2647 篇 SKILL.md）**，
`invariant / invariant checking / model checking / temporal logic` 一组**两边都是 0 命中**
（连 vendored red-teaming 语料也算进去 → 是真空白，不是过滤规则造成的空白）。

对照已有技能的分工：

| 技能 | 被判定对象 |
|---|---|
| `agent-plan-adherence-2026` | agent 声明的**计划** |
| `agent-termination-gate-2026` | agent 声明的**完成状态** |
| `agent-observation-fidelity-2026` | 工具结果的**内容** |
| `agent-oracle-strength-2026` | **判定器本身**的判别力 |
| **本技能** | **运行时自身**在 trace 层面的契约义务 |

---

## 二、核心结论（2026 四篇论文）

### 1. 违规住在轨迹的「负空间」里，不在任何一次调用上
**VIGIL**（arXiv:2606.26524）的 running example：agent 产出运动估计 M，跳过验证步骤，
把未验证的 M 直接喂给下游 mask 生成器。**每一次单独看都合规**，最终产物也过所有 schema 检查 ——
但它建立在一个没人验证过的中间产物上。

> 违反不在任何一次调用上，而在**从未发生的那次调用**里。

VIGIL 用 SMT 把策略编译成「有限轨迹上的时序约束」，因此能抓到依赖**事件顺序 / 参数关系 /
跨调用值流**的违规，而单调用过滤器抓不到。实测 95.8% recall / 89.6% precision，
并在部署的技能生态里挖出 34 个真实违规（含一个被 NVIDIA 确认的规格缺陷）。

### 2. 执行本身可以是一个可验证对象
**Proof of Execution**（arXiv:2607.05397）把一次执行定义成三元组 `x=(C,T,R)`：
契约 C、事件流 T、重放上下文 R。**良构谓词 + 5 条 validator 可检查的不变式**构成有效谓词：

```
PoE(C,T,R) = 1  ⟺  WF(C,T,R) ∧ I₁ ∧ I₂ ∧ I₃ ∧ I₄ ∧ I₅ₐ
```

5 条语义保证 = 授权 / 路径合规 / **拒绝时零副作用** / 历史完整性 / 可重放。
原型里单条最小流程 +2.7ms、并发批处理 +4.4%，8 事件轨迹压到 ≈1.1KB。

**关键区分**：PoE 的 5 条不变式全部是**运行时的**义务（不是 agent 的义务）。
这正是本技能与 plan-adherence 的分工线。

### 3. 「协议连通」不等于「执行受控」
**MCP 不变量基准**（arXiv:2606.29073）定义 8 条不变式，第一条就是
**I1 元数据非权威**：工具描述和 prompt 不能授予权限、不能覆盖策略。
其后是 I2 批准不能绕过授权、I3 调用方资源不能覆盖 provider 的规范资源、
I4 主体绑定、I5 作用域化调用、I6 数据管道源与靶双检、**I7 拒绝路径可审计**、I8 会话状态显式。

> **元数据不是权威** —— 这一条直接对应本机现实：
> `SKILL.md` 里的 `allowed-tools` 只是**元数据**，运行时消费与否是另一回事。

### 4. 验证应当是一层架构，不是一次自检
**Verification as an Architectural Layer**（arXiv:2609.31937）把 V-model 搬到 agent 上：
每个规格层级配一个专属 verifier，**确定性控制器强制每个裁决**，记忆只由验证结果写入。
4 条验证条件：V1 外部性 / V2 权威性 / V3 配对性 / V4 有界终止。

其 pilot（MuSiQue 四跳、8B backbone、47 次执行）：
**两个无验证配置 10 题全未答出**，每次都撞步数上限或 provider token 上限；
带验证但无 planner 的配置答出 8 题。**确定性门（gate）零边际成本地产出了 9 次纠正中的 8 次**。

> ★ 与本技能直接相关：**只有验证过的产物才能被声明为完成**。

---

## 三、本机实测（500 个 session，2026-12-29）

审计器：`~/.hermes/skills/research/agent-trace-invariant-2026/scripts/trace_invariant_audit.py`

```
审计 session 数: 500
finding 总数    : 4  (涉及 4 个 session)

规则                                 总数     压缩可能     排除压缩后
T2_call_resolution                  4          0            4
```

**4 条全部逐条查证为真阳性**：4 个 session 的 `end_reason` 都是 `startup_orphan_reap` ——
进程在工具调用**返回之前**被杀了（孤儿回收），所以那次调用永远不会有结果。
调用位置都在轨迹尾部（tail=2，即倒数第 2 个事件）。

**T1 / T3 / T4 在 500 session 上 0 命中**，且这个「0」是**变异测试证明过的**
（见下节），不是「审计器没读数据」。

### 审计器跑在真实数据上遇到的 4 个假阳性（全部已修）

| 坑 | 症状 | 修法 |
|---|---|---|
| **拒绝信号扫到了自由文本** | 网页正文里出现 "blocked"/"requires approval" → 429 次误判为「拒绝」 | 拒绝信号**只能**来自结构化字段（`error` / `status`）；自由文本只用于路径/关键词扫描 |
| **工具报错被当成拒绝** | `status=error` / `exit_code!=0` → 误判为守卫拦截 | 拒绝 = **执行根本没发生**；报错 = 执行了但失败。两者语义不同 |
| **中文否定词用裸单字** | `无` 命中「全部」、`未` 命中「未来」 | 必须用完整短语（`未发布`/`尚未`/`仍只`）+ 紧邻计数词（`已发布0章`） |
| **完成声明按动词匹配** | 「the installed version v0.19.0」「mini-swe-agent v2 已发布(Apache 2.0)」全被当成完成声明 | 完成声明必须**锚定到具体产物路径**；无路径锚点 → 不报（宁漏勿误） |

> ★ 第 1 条和第 4 条的代价一样大：初版把 12 条 finding 里的 8 条判成违规，
> 逐条查证后**假阳性率 67%**。一个把 4 条真问题报成 12 条的审计器，
> 会让人直接关掉它 —— 那等于把防护拆了。

### 另外两个必须排除的口径

- **`read_file` 必须在证据集合里** —— 它就是 VIGIL 说的**验证事件**。
  漏掉它会把「写完 → 回读 → 声称完成」这条**完全正确**的轨迹判成违规
  （初版就误报了 7 条日报，全部是 `agent_core.py daily` 写完 + `read_file` 回读的正确轨迹）。
- **还在跑的 session 不能报 T2** —— 最后那个调用本来就还没返回。
  必须查 `sessions.ended_at IS NULL` 排除 live session。
- **compacted session 不能报 T1/T2** —— 压缩把早期 assistant 行折叠掉了，
  那些工具结果自然找不到来源，是记录机制问题不是运行时问题。

---

## 四、审计器的四条不变式

| 规则 | 含义 | 论文来源 |
|---|---|---|
| `T1_trace_completeness` | 工具结果必须有对应的发起来源（无来源 = 不可追溯的副作用） | PoE A5 / I4 |
| `T2_call_resolution` | 发起的调用必须有结局（被切断 = 轨迹不完整） | PoE A5 / I5a |
| `T3_deny_then_effect` | 守卫拒过的目标，之后不应又成功改到（运行时给了矛盾裁决） | PoE I3 + MCP I7 |
| `T4_claim_without_evidence` | 声称完成某产物，轨迹里必须存在真的动过该路径的调用 | VIGIL 负空间 + PoE I4 |

### 证据面
`~/.hermes/state.db` 的 `messages` 表：
`assistant.tool_calls`（JSON 字符串，**非 ASCII 转义成 `\uXXXX`**，需 `json.loads` 一次）
+ `messages.tool_call_id` ↔ `tool_calls[].id` 关联出「调用 → 结果」配对。

⚠️ **`tool_name` 列在部分行是 NULL**，要靠 assistant 行的 `tool_calls[].id`
→ `messages.tool_call_id` 三段关联补齐。

---

## 五、验收标准（★ 审计器要证伪自己）

一个「0 finding」的审计器有两种可能：**(a) 真没问题；(b) 根本没读到数据**。
两者的输出**完全一样**。所以「0」不能自证。

必须过两层：

1. **构造反例**（合成 trace）→ 证明分类逻辑对
2. **变异真实数据** → 证明审计链路（DB → 解析 → 判定）是通的

```
python3 ~/.hermes/skills/research/agent-trace-invariant-2026/scripts/trace_invariant_negative_test.py
```

本轮 **25 项断言全 PASS**（16 项构造反例 + 6 项真实数据变异 + 加载检查）：
- 4 条规则各自能被报出
- 3 个已知假阳性源被排除（自由文本 blocked / 工具报错 / 已批准）
- 4 个 T4 假阳性源被排除（否定语境 / 形容词式「已安装版本」/ 第三方项目「已发布」/ 有证据）
- 中文路径能识别
- 空输入 / 坏 JSON 不崩
- **变异1**：注入孤儿结果 → 必须报 T1
- **变异2**：删掉一个工具结果 → 必须报 T2
- **变异3**：注入「拒绝后写入」→ 必须报 T3；还原为「也被拒」→ T3 必须消失
- **变异4**：移除证据调用 + 改写最终文本 → 必须报 T4

> ★ 变异测试的**基准 session 必须挑「未压缩 + 已结束」的**：
> 在 compacted session 上做 T1/T2 变异**测不出链路**（审计器正确地跳过了它）。
> 2026-12-29 实测踩到：第一次变异测试在 compacted session 上跑，T1/T2 两项假失败。

---

## 六、怎么跑

```bash
# 审计（默认取工具调用量最大的 500 个 session）
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-trace-invariant-2026/scripts/trace_invariant_audit.py \
  --sessions 500 --out /tmp/ti.json

# 负控 + 变异测试（改完审计器**必须**跑）
~/.hermes/hermes-agent/.venv/bin/python \
  ~/.hermes/skills/research/agent-trace-invariant-2026/scripts/trace_invariant_negative_test.py
```

---

## 七、可迁移的通用教训

1. **审计器审运行时，也要审「判定器审运行时」的链路。**
   「0 漂移」「0 违规」这类干净结论，**必须配变异测试**才算数。

2. **语义相近 ≠ 语义等价。** 「工具报错」和「守卫拒绝」在字符串上很像，
   在**执行语义**上完全相反：前者执行了（可补偿），后者根本没执行（无副作用）。
   把两者混为一谈会造出整批假阳性。

3. **拒绝/错误信号必须来自结构化字段。** 自由文本（网页、日志、代码）
   里到处是这些词。

4. **中文判定词不能用裸单字。** `无`/`未`/`将` 在正常句子里极常见。

5. **完成声明要锚定到产物，不能锚定到动词。** 「已安装版本 v0.19.0」
   是形容词，「mini-swe-agent 已发布」是描述第三方。

6. **「该有的事件没发生」要靠「负空间」检查**：
   不是问「有没有坏调用」，而是问「轨迹里**缺**了哪个本该出现的调用」。

---

## 八、来源

- VIGIL: Runtime Enforcement of Behavioral Specifications in AI Agent Skills — https://arxiv.org/abs/2606.26524
- Proof of Execution: Runtime Verification for Governed AI Agent Actions — https://arxiv.org/html/2607.05397
- From Tool Connection to Execution Control: Benchmarking Security Invariants in MCP-Style Agent Runtimes — https://arxiv.org/pdf/2606.29073v1
- Verification as an Architectural Layer for LLM Agents — https://arxiv.org/html/2609.31937v2
