---
name: agent-handoff-debt-2026
description: Use when auditing the cost of resuming interrupted or handed-off agent work — cron jobs that re-run, agent takeover, session resume after crash, "another agent already did part of this". Covers handoff debt measurement, handoff-view fidelity (repo-only vs raw trace vs summary vs structured), the non-monotonic fidelity result, and evidence-class ranking of handoff payloads.
triggers:
  - 交接债务
  - handoff debt
  - 接手成本
  - 重发现成本
  - rediscovery cost
  - 接力成本
  - 中断续跑
  - resume cost
  - context reconstruction
  - 交接视图
  - handoff view
  - 交接保真度
  - handoff fidelity
  - 恢复代价
  - takeover
  - 接手别人留下的活
  - 重复发现
  - 继承状态
  - predecessor context
  - 跨轮重复读取
  - zero-information re-read
version: "1.0"
author: saber
created: "2027-01-02"
license: MIT
related_skills:
  - agent-durable-execution
  - agent-interrupt-truthfulness-2026
  - agent-recovery-continuity
  - agent-recovery-routing-2026
  - agent-tool-effect-semantics-2026
  - agent-observation-fidelity-2026
  - agent-context-compression-policy
  - agent-context-file-effectiveness-2026
  - agent-semantic-drift-2026
  - agent-durable-execution
---

# 交接债务层 (Handoff Debt Layer) — 接手别人的活要花多少

研究主题：**agent 中断/交接的量化代价** —— 「上一个 agent 干到一半，我接手」到底要多付多少钱。

> **本技能与既有技能的分工（互不重叠）**
>
> | 技能 | 回答的问题 |
> |---|---|
> | `agent-durable-execution` | **怎么做到**不丢（Temporal/DBOS/Restate/DO 的持久化执行） |
> | `agent-interrupt-truthfulness-2026` | 中断后框架**对模型说了什么**是否越界 |
> | `agent-recovery-continuity` | 回滚/恢复**怎么实现**（文件系统恢复、SF1-SF5 失效模式） |
> | `agent-recovery-routing-2026` | 工具失败后**选哪种恢复动作** |
> | `agent-tool-effect-semantics-2026` | 一次调用**对世界的效果**能不能撤销 |
> | **本技能** | **接手一次中断/交接，实际多付了多少代价**（量化层） |
>
> 既有技能全是「怎么做 / 说什么 / 选什么」，**没有一条回答「代价是多少、怎么量」**。

---

## 一、核心反直觉结论（最重要）

**「交接时给后继 agent 越多上下文越好」是错的 —— 保真度是非单调的。**

来源：ContinuityBench（Gulati, ICML 2026 CTB Workshop）—— tau-bench / AppWorld / TerminalBench，
GPT-5.1 + Gemini 3 Flash：

- 中断使平均任务成功率从 **41.7% → 28.0%**（-13.7pp）。
- 交接保真度三档：**h0** 无前序上下文 / **h1** 结构化摘要 / **h2** 摘要 + 完整动作历史。
- **h1 在 18 组「基准×模型×中断点」设置中的 11 组里优于 h2。**

> ★ **越多的上下文反而更差**，这是「更多上下文总是更好」这个默认直觉的直接反例。
> h2（摘要+全量动作历史）比 h1（只有结构化摘要）**更容易让后继 agent 过度纠偏**。

**三种恢复失败（可作本机审计的分类法）**：

| 失败型 | 表现 | 本机对应 |
|---|---|---|
| **conversational frame drift** | 恢复了动作，但丢了任务框架——接着做，却做成了另一个任务 | 交接后目标漂移 |
| **recovery churn** | 在恢复动作上反复打转（试A→不行→试B→又回到A） | 重复读同一文件、重复试同一脚本 |
| **over-steering from richer context** | 给的上下文越丰富，后继越容易被细节带偏 | h2 < h1 的机制 |

**恢复代价随中断深度增长**：Session State Recovery（arXiv:2612.00477）实测
无会话快照的恢复通过率 TauBench 78% / AppWorld 95%，**成功时多付 22–25% token**，
且**中断越晚越贵**——因为要重做的已完工作更多。**大部分额外开销是"重做"，不是"失败"。**

---

## 二、交接视图四档与实测代价（arXiv:2606.02875, EMNLP 2026 main）

75 个 SWE-bench Verified 源任务 → **181 个交接点** → 3 个后继模型 × 4 视图 × 181 = **2,172 次接手运行**。

| 视图 | 交接内容 | 中位数 agent events | prompt tokens | Qwen→Qwen 解决率 |
|---|---|---|---|---|
| **repository only** | 只有仓库状态 | 99 | 1.63M | 46.4% |
| **raw trace** | 完整事件日志 | 41 (**-59%**) | 811k (-50%) | 52.5% (**+6.1pp**) |
| **summary notes** | 自由文本笔记 | 53 (-46%) | **602k (-63%)** | 51.4% (+5.0pp) |
| **structured notes** | 固定字段契约 | 55 (-44%) | 660k (-60%) | 50.8% (+4.4pp) |

**★ 三条被广泛误引、本技能独立复算后修正的结论：**

1. **「结构化交接优于自由摘要」不成立。**
   复算：结构化 660k vs 摘要 602k = **结构化多花 9.6% token**；
   解决率 +4.4pp vs +5.0pp，**差的 95% CI 跨零**（p=0.134）。
   → 结构化笔记**既不更准也更贵**。
2. **raw trace 增益最大 ≠ raw trace 是最好的交接。**
   它在三个后继模型上解决率增益都最大（+6.1/+6.6/+14.9pp），但 token 是摘要的 **+35%**，
   且字符体量 87k 中位 / 471k 最大（原始 trace 不可规模化）。
3. **「-44% events」不是「-44% 动作」。**
   论文定义 event = **LLM 动作 或 工具观察**。99→55 events 实际约等于 **50→27 次模型调用**（-46%）。
   引用时必须写清是 model calls 还是 events。

### 载荷的真价值：按**证据类别**分层，不按字段

第三方 dive（EMNLP 2026 正式版核验）给出的字段级价值排序：

| 证据类别 | 解决率增益 |
|---|---|
| **失败证据**（观察到哪些失败了） | **+16.1 ~ +19.4pp** |
| **验证证据**（交接点的验证结果） | **+14.7pp** |
| 变更文件清单 | 仅 +4.0pp（后继本来就能 `git diff`） |

> **★ 最有价值的交接字段是"失败证据"和"验证证据"，不是"改了哪些文件"。**
> 因为改了哪些文件后继可以自己 diff 出来，而"试过什么、为什么不行"无法从仓库状态重建。
> ★ **该论文没有做逐字段消融**，字段清单是模板不是被证明的排序。上表是证据类别级别的，
> **不可引用为「字段 X 精确值 Y」**。

### 结构化交接契约的真实字段（论文 App C 渲染版）

- **确定性填充（7）**：仓库变更状态 / 变更的源文件 / 观察到的非源产物 / 最近一次源变更后的验证结果 /
  前任最后一次验证命令 / 最近验证证据 / 延续状态标签
- **模型填写（7）**：问题理解 / 已完成工作 / 观察到的证据 / 观察到的失败或错误证据 /
  剩余不确定性 / 回滚备注 / 建议的下一步

> ★ 论文摘要里说的 "changed files, validation evidence, uncertainty, rollback risk, **verification**"
> ——**渲染后的契约里没有叫 verification 的字段**，它渲染成 "rollback notes"。引用字段清单要用 App C 版。

---

## 三、交接债务的三个维度（本技能框架）

接手一次中断的代价 = 三个轴的乘积，缺一不可：

| 轴 | 问题 | 本机可测指标 |
|---|---|---|
| **A. 发现代价 (rediscovery)** | 后继要花多少力气才知道前任干了啥 | 重复读取次数、零信息重读占比、交接产物消费延迟（工具调用序号） |
| **B. 保真度 (fidelity)** | 给什么形式的前序状态最划算 | h0/h1/h2 对照；**注意非单调** |
| **C. 可逆性 (reversibility)** | 接手时还有多少回旋余地 | Idempotent / Reversible / Compensable / Irreversible 四档（arXiv:2604.23283） |

### C 轴：可逆性分级与「灵活性被可逆性所界定」

arXiv:2604.23283 *Revisable by Design*（复旦 + NUS）：

- **可逆性四档**：Idempotent / Reversible / Compensable / Irreversible（记作 {I, R, K, X}）。
- 状态两层：**epistemic（认知层，永远可回滚）** 与 **world（世界层，部分可回滚）**。
- **核心定理（Irreversibility Cost Principle）**：冲突的 **K 类**动作带来**不可避免的补偿代价**；
  冲突的 **X 类**动作使**完整满足规格变得不可能**。
  → 「这些代价是动作空间的属性，不是算法的属性」——换更强的 planner 也救不回来。
- **Revision Absorber**（Earliest-Conflict Rollback 规则）：质量与「暴力全量重启」**统计上不可区分**，
  但**少浪费 14.6× 已完成工作**（n=1,008，DeepSeek-V3）。
  统计检验：Δquality = -0.11（95% CI [-0.27, 0.05] 跨零，d=-0.12 可忽略），
  Δwaste = -10.0（d=-2.05 极大效应）。

> **★ 对 agent 工程的直接含义：交接设计必须先问「这活可逆吗」，而不是先问「给多少上下文」。**
> 可逆的任务（读代码、改草稿）→ 交接是纯收益。
> 不可逆的任务（上传发布、发消息、付款）→ 交接的收益被补偿代价吃掉，
> **正确做法是别交接，而是把不可逆动作推到交接点之后**。

---

## 四、本机实测：Hermes cron 就是「repository-only 接手」

本机 16 个 cron job，每个 job 的每一轮 run 都是**独立 session**，
上一轮的产出**只通过文件留在磁盘上**。这在结构上等同于 ContinuityBench 的
**repository only** 视图 —— 后继 run 只能看到世界状态，看不到前序轨迹。

审计器：`~/.hermes/scripts/handoff_debt_audit.py`（只读）
负控：`~/.hermes/scripts/handoff_debt_negative.py`（7/7 PASS）

**证据源 = state.db 真实 tool_calls + session 行，不是 agent 自述。**
（自述已被证明不可靠，见 `agent-plan-adherence-2026`。）

### 审计规则

| 规则 | 内容 |
|---|---|
| **H-01** | **数据级**识别交接通道：前一轮写过某路径、后一轮读过它。指标 = 后继首次消费该交接产物的**工具调用序号**（越大 = 重新发现越多）。★ **不许用 prompt 文本匹配判定**（见下方教训） |
| **H-02** | 重读放大：同一次 run 内重复读同一目标的比例。阈值 = **总体中位数**（不设魔法常数） |
| **H-03** | 写前观察突发：首次 write 前的观察占比。★ **守卫**：只有 ≥50% 的 run 有写阶段才适用（只读报告型 job 本来就不写） |
| **H-04** | 压缩摧毁会话内交接通道：被压缩的 run 占比 |
| **H-05** | 无单位模型守卫：没有 baseline 就不出结论 |
| **H-06** | **零信息重读**：跨轮重读的文件，其当前 mtime 证明它在**早先那轮开始后从未被修改** → 两轮读到的字节完全相同 → 后一次读取**可证明**零新信息 |
| **H-07** | 零信息重读占**全部**定向读取的比例（分母是全部读取，不是跨轮重读子集） |

### 本机实测结果（9022 session / 624 run 映射到 8 个有基线的 job）

**H-01 交接通道消费延迟**（= 后继在真正用上前任状态前，先花了多少工具调用重新发现）：

| job | runs | 交接产物 | 消费该产物的 run | 中位消费延迟(调用数) |
|---|---|---|---|---|
| 记忆系统·每周优化 | 3 | 4 | 1 | **110** |
| 自主进化日报 | 72 | 26 | 9 | 24 |
| 自主进化周报 | 11 | 5 | 2 | 14 |
| 规则怪谈·每日上传 | 8 | 52 | 5 | 7 |
| 规则怪谈·每日8章 | 16 | 104 | 13 | 4 |
| 全网自主研究 | 363 | 688 | 241 | **0** |
| Daily Evolution Report | 68 | 2 | **0** | — |
| UAV Industry Daily Brief | 83 | 1 | **0** | — |

> ★ **最后两个 job 的交接产物数 ≈ 0 或消费率 = 0**：它们几乎纯靠外部信息（web_search），
> 没有可继承的世界状态，所以没有交接债务——**这说明"交接债务"是可以在本机被证否的，不是无脑套用**。

**H-06 零信息重读（可证明）**：

| job | 跨轮重读 | 零信息重读 | 中间被改过 | 零信息/全部读取 |
|---|---|---|---|---|
| **规则怪谈·每日上传** | 19 | **15** | 4 | **17.65%** |
| Daily Evolution Report | 5 | 2 | 3 | 6.45% |
| 自主进化日报 | 25 | 6 | 19 | 3.57% |
| 规则怪谈·每日8章 | 63 | 6 | 57 | 3.39% |
| 全网自主研究 | 373 | 1 | 372 | 0.11% |
| 自主进化周报 / 记忆系统 | 5 / 4 | 0 | 5 / 4 | 0% |

**★ 头号发现：「规则怪谈·每日上传」17.65% 的定向读取是可证明的零信息重读**，
且零信息重读占其**跨轮重读**的 **78.95%**。人工核验样本：

- `chapters/第70章.txt`（mtime 1798501786，早先 run 开始于 1798421451 之后 → 文件在两轮之间被改过 → **不计入**，正确排除）
- `fanqie_set_draft_chapno.py`（mtime 1798097898 < 早先 run 开始 1798421451 → **未改动** → 计入零信息，判定正确）
- `gen_chapters_json.py`（mtime 1798251245，连续三轮都早于各自早先 run 开始 → 三次零信息重读）

> **可落地的结论**：上传 job 每轮都要重读 `gen_chapters_json.py` / `fq_verify_all_drafts.py` /
> `fanqie_set_draft_chapno.py` —— 这些脚本**在多轮之间从未变过**，
> 后继 run 完全可以只读一次然后信任结果。**这是纯浪费，可直接省掉。**

### H-03 观察突发（守卫后）

只有 4 个 job 适用（有写阶段），2 个 ≥0.5：
- 记忆系统·每周优化：写前观察占比 **84.2%**
- 全网自主研究：**61.9%**
- 规则怪谈·每日上传 / 每日8章：37.1% / 22.4%（健康）

---

## 五、三个可迁移的工程铁律

1. **交接载荷的排序是「失败证据 > 验证证据 > 变更清单」。**
   写交接说明时，先写「试过什么、为什么不行、上次验证结果是什么」，
   再写「改了哪些文件」——后者后继自己 `git diff` 就有。
   ★ **并且不要因为"结构化"就多写字段**：结构化比自由摘要多花 9.6% token 且并不更准。
   **自由摘要 + 失败证据** 是性价比最高的交接格式。

2. **接手成本要用"后继第一次用上前任状态时已经花掉多少调用"来量，不要用"读了多少文件"。**
   本机「记忆系统·每周优化」中位 **110 次调用**才消费到交接产物——
   这类数字才指向真正的浪费点；文件计数完全看不出。

3. **可逆性决定交接策略，不可逆动作要推到交接点之后。**
   依据 arXiv:2604.23283 的 Irreversibility Cost Principle。
   本机对应场景：番茄**上传**（不可逆：写平台草稿）应尽量与**写作**分离成独立 job
   ——本机 2026-12-24 已经这么拆过一次，且那个拆分的真实根因
   恰恰是「同一轮里前段任务吃光预算，后段任务被截断」，**与交接债务是同一族问题**。

---

## 六、本技能在审计中抓到的自身错误（可迁移教训）

| # | 我犯的错 | 症状 | 修法 |
|---|---|---|---|
| 1 | **用 prompt 文本匹配判定交接通道** | 6/8 个 job 被误判「无交接通道」，但实际它们从 `progress.json` / 队列 JSON 读状态 | 交接通道必须由**数据**判定：前一轮写过什么路径、后一轮读了什么。负控 N-07 专门验证「只改 prompt 不得改变判定」 |
| 2 | **只读型 job 被 H-03 判为缺陷** | burst=1.0 全表告警，但日报/早报 job 本来就不写文件 | 规则加**适用性守卫**：只有 ≥50% run 有写阶段才适用。负控 N-06 |
| 3 | **H-06 的判定条件是恒真的（vacuous）** | 用 `mtime_j <= mtime_i`，但两个操作数都是**同一个当前 mtime**，比较永远成立 → 所有重读都被误报为零信息 | 唯一可证明的情形是 `mtime <= 早先那轮的开始时间`。**文件在两轮之间被改过的情况一律不计入**（不可证明就不声称）。负控 N-01/N-02/N-05 |
| 4 | **首版审计器 `hits` 阈值用了魔法常数 0.30** | 与本机分布无关 | 改为**总体中位数**做阈值（H-02） |
| 5 | **口径混淆** | 把"零信息重读占跨轮重读"当成"占全部读取" | 拆成两个指标 H-06 / H-07，分母不同，结论强度差一个量级 |

> **★ 通用不变量**：**每条断言必须能被证否。**
> 负控三层全用上：构造反例（N-01/N-02）、真实安装已知阳性（N-04）、**变异真实数据**（N-05）。
> N-05 是唯一能抓住「规则恒真」的那一层——本次就是它抓住了第 3 条。

---

## 七、来源

**论文**
- KC & Budathoki, *Handoff Debt: The Rediscovery Cost When Coding Agents Take Over Interrupted Tasks*,
  arXiv:2606.02875 (v2 2026-08-30) / **EMNLP 2026 main, pp. 17110–17126, DOI 10.18653/2026.emnlp-main.738**
  代码：github.com/anjilab/agent-handoff-debt
- Gulati, *ContinuityBench: A Framework and Taxonomy for Evaluating Agent Recovery from Interrupted State*,
  ICML 2026 CTB Workshop — openreview.net/pdf/93d0bd39f66f01a5565ae496208d39676dde78ec.pdf
- Suneja et al., *Measuring Session State Recovery for Crashed LLM Agents*, arXiv:2612.00477
- Chang et al., *Switch-SWE: Do Coding Agents Hold Focus When Switching Between Unfinished Tasks?*, arXiv:2611.02017
- Li et al., *Handoff State Continuity Benchmark (HSC-Bench)*, arXiv:2610.36523（1039 任务，
  结构化交接状态对**每个**模型的证据恢复都有提升，但对大多数模型的延续提升有限；
  **证据恢复排名 ≠ 延续表现排名**）
- Zhai, Li & Wang, *Revisable by Design: A Theory of Streaming LLM Agent Execution*, arXiv:2604.23283
- 第三方核验 dive：github.com/pestopoppa/epyc-root `research/deep-dives/harness-inference-20261106/intake-2653.md`
  （EMNLP 正式版核验 + 字段级收窄，本技能的 §二 修正结论主要来自此处，并已独立复算）

**本机脚本**
- `~/.hermes/scripts/handoff_debt_audit.py` —— 只读审计器（H-01~H-07）
- `~/.hermes/scripts/handoff_debt_negative.py` —— 负控（7/7 PASS）
- `~/.hermes/scripts/plane_scan4.py` —— 空白面扫描（第 7 组关键词）
