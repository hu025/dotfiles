---
name: agent-plan-adherence-2026
description: 计划遵守度层 — agent 声明的计划步骤是否真被执行(PPC/POC/PPF)。含 2026 年四篇论文实证(Langutory/LIVEPLAN/RGE/Declaration-Gap)、轨迹级审计器(证据=state.db 真实工具调用而非 agent 自述)、慢性漏步检测、以及"计划写在 prompt 里只是 advisory"的强制化设计。Use when auditing whether an agent followed its own plan, detecting skipped steps, measuring plan drift in long-horizon cron/subagent runs, or when a job's self-report says "done" but the trajectory shows otherwise.
trigger: 计划遵守度 / 计划漂移 / plan adherence / plan compliance / 漏步 / 跳阶段 / PPC / POC / PPF / Langutory / LIVEPLAN / trajectory audit / 声明-执行差距
version: "1.0"
author: saber
tags: [agent, planning, evaluation, observability, process-metrics, cron, audit]
related_skills: [agent-tool-effect-semantics-2026, agent-failure-attribution-2026, agent-proxy-gaming-2026, autonomous-self-improvement, long-horizon-terminal-bench]
---

# 计划遵守度层 (Plan Adherence Layer)

## When to Use

- 想知道 agent **是不是真按它自己声明的计划做的**（而不是只看它说做完了）
- 某个长任务 cron / subagent 反复漏掉固定步骤 → 找「慢性漏步」
- 任务成功率上不去，怀疑是**执行漂移**而不是能力不足
- 设计「把计划写进 prompt」这类机制前，需要知道它到底有没有约束力
- 审计 agent 的自述可信度（自述 vs 轨迹证据）

## When NOT to Use

- 只是想知道任务成没成功 → 看成功率指标，不要上过程指标
- 单步动作是否合法 → 那是 guardrail / policy 的事，不是计划遵守度
- 计划只有 1-2 步 → 统计意义不足，指标会失真

---

## 一、核心结论（2026-12 四篇论文 + 本机实测）

### 1. 计划写在 prompt 里 = advisory，执行引擎没有强制机制

**[P4] Oota et al., arXiv:2609.38108**（Plan Declaration–Execution Gap）
通用 Plan+ReAct 只有 **22–45%** 的轨迹保留了声明的规划结构（且计划越长越差）。
换成 **pattern-specific executor**（把计划结构写进**执行器**，不是只写在 prompt 里）后：
任务成功率 **0.48→0.92**（ALFWorld）、**0.36→0.44**（SWE-bench Verified）。

> **这是本技能最重要的一条**：`## 第N步:` 写在 prompt 里 = 祈祷，不是控制。
> 想真约束，得在执行侧建门禁。

### 2. 计划遵守度是三个独立维度，不是一个数

**[P1] Liu et al., arXiv:2604.12147**（首个大规模分析，16,991 条 SWE-agent 轨迹）

| 指标 | 全称 | 含义 |
|---|---|---|
| **PPC** | Plan Phase Compliance | 阶段**覆盖**：走过的阶段 / 计划阶段总数 |
| **POC** | Plan Order Compliance | **顺序**：被观测阶段的相对次序正确率 |
| **PPF** | Plan Phase Fidelity | **保真**：每个阶段内行为的完成度 |

**六个反直觉结论**：
1. **没有计划**时 agent 退回训练期内化的工作流，成功率下降。
2. **一个次优的计划比完全没有计划更糟**（删一个 agent 平时就忽略的阶段，绩效反而下降）。
3. 给计划**加阶段**（与模型内化策略不一致时）会**降低**表现 —— 不是阶段越多越好。
4. **周期性重述计划**能减少违规并提升成功率（每 5 步重注入一次）。
5. 更难的 benchmark 上遵守率**平均再降 13%**。
6. 违规主因：微调范式 / 上下文窗口压力 / 数据污染 / 过拟合 / 短期奖励优化。

> 推论：**本机 cron job 的 prompt 越写越长 ≠ 越可靠**。规则怪谈那个 job 的 prompt 已有 13 步 5220 字符，
> 遵守度 PPC 只有 0.85，且第 5 步「同步台账」经常漏 —— 这与结论 3 一致（阶段与执行习惯不匹配）。

### 3. 判定与建议必须解耦

**[P2] Hirzel et al., LIVEPLAN, arXiv:2608.06701**
确定性规则监控器负责「**判**」（不调 LLM → 不会幻觉出不存在的问题），
只有判定命中才调 LLM 出「**怎么纠偏**」的高层建议。

收益：resolution rate 提升 **up to 15.2%**（平均 9.9%）；
阻塞类漂移（Plan Violation / Action Oscillation）
从 **55.63%→34.37%**（Pro）、**40.27%→13.67%**（Verified）。

**关键反例**：Periodic Advisor（每步都问 LLM）触发更密、成本更高，但**成功率更低**
—— 因为 Advisor 给了误导性建议。**更频繁地干预 ≠ 更好。**

### 4. 单步信号不足以判定前缀级漂移

**[P3] He et al., arXiv:2608.17718**（RGE / Ontological Trust）
监控对象是**轨迹前缀与被授权任务的关系**，不是单步合法性。三个轴：**Role / Goal / Evidence**。

9 个 step-local 指标（token 不确定性、语义一致性、因果接地…）里最好的只有 **73.49% AUC**，
Predictive Entropy **接近随机**（三个评测器都是）。

> **设计原则**：LLM 只做「解析」（把步骤解析成结构化字段），
> 状态更新 / 投影 / 告警决策全确定性 → 输出**可回放可审计**的轨迹。

---

## 二、本机落地：轨迹级计划遵守度审计器

### 证据面选型（关键决定）

| 候选证据 | 问题 |
|---|---|
| agent 自述（Response 文字） | **会骗人**。2026-12-27 规则怪谈那轮自述「8 章写完」，轨迹里只到第 64 章 |
| cron 产物 markdown | 同上，只是自述的另一种形态 |
| **state.db 的 `messages.tool_calls`** | ✅ **真实工具调用序列**，含 tool_name + 完整 arguments |

**证据面 = `~/.hermes/state.db` 的 `messages.tool_calls`。**

### 三个数据面的连接

```
计划声明面: ~/.hermes/cron/jobs.json → 每个 job 的 prompt → 抽 "## 第N步: 标题"
执行轨迹面: ~/.hermes/state.db → sessions(source='cron') → messages.tool_calls
会话映射:   sessions.title = "<job 名称> · <时间>" → job_name_to_id(jobs.json)
```

`sessions.title` 的格式 `"全网自主研究 · Dec 27 20:21"` 是 job 名 + 时间，
用 `title.split(" · ")[0]` 就能映射回 `jobs.json` 的 `name` 字段。

### 判定逻辑：整条轨迹匹配，不是切片窗口

**踩过的坑（2026-12-28 实测）**：论文的 Langutory 假设步骤严格串行，
我第一版按「首次命中位置」把轨迹切成窗口，结果：

| 版本 | 规则怪谈那轮的真实情况 | 审计器报的 |
|---|---|---|
| v1（切片窗口） | 写了 9 章（57–65），审计调用 20 次 | 「写 8 章正文」matched=1 → PPC=0.00 |
| v2（整条轨迹匹配） | 同上 | matched=29 → PPC=0.85 ✅ |

真实执行里计划步骤是**交错**的：写第57章 → 审计 → 写第58章 → 审计…
所以正确口径是：
- **PPC（覆盖）**：该步骤在轨迹里**至少出现过一次**满足其证据模式的动作
- **POC（顺序）**：用各步骤**首次命中位置**排序，看是否单调递增
- **PPF（保真）**：命中次数 ≥ 2 的步骤占比（只做一次 = 弱完成）

### 规则匹配：最长关键词优先

步骤标题 → 「什么工具调用算做到了这一步」，靠一张 `TOOL_RULES` 映射表。

**坑**：通用词会抢走专用词的规则。
标题「写 8 章正文」包含「写」，如果按**首个命中**选规则，就会选到通用「写 → write_file」，
丢掉专用的「chapters/第N章.txt」路径约束 → 大面积假阴性。

**修法**：按**最长关键词**优先匹配（specificity = 命中的关键词长度）。

### fail-open：unknown 排除出分母

没有可用规则的步骤 → 标 `unknown`，**不计入分母**。
否则「没有规则可判」会被算成「没做」。

> 通用教训（与 2026-12-21「中文 + 空输入 + 重复项」三关同源）：
> **「省了多少」不是验收标准，「召回命中率」才是。**
> 一个把正确步骤筛掉、却报告 PPC=0 的审计器，比没有审计器更危险。

---

## 三、脚本

### 位置

- 源（dotfiles 仓库）：`~/dotfiles/skills/research/agent-plan-adherence-2026/scripts/`
- 运行时真相（技能实际生效位置）：`~/.hermes/skills/research/agent-plan-adherence-2026/scripts/`

### 用法

```bash
# 全 fleet 审计（默认看最近 400 轮 cron session）
python3 ~/.hermes/skills/research/agent-plan-adherence-2026/scripts/plan_adherence_audit.py

# 单 job + 逐轮明细
python3 .../plan_adherence_audit.py --job 4d64c92af127 --detail

# JSON
python3 .../plan_adherence_audit.py --json

# 看某个 job 的真实工具调用序列（取证用）
python3 .../plan_adherence_audit.py --job 4d64c92af127 --per-call

# 负控测试（改过判定逻辑后必须跑）
python3 .../plan_adherence_negative_test.py
```

### 本机实测结果（2026-12-28）

```
job            name                   轮数    PPC    POC    PPF     均调用
d471e349afac   规则怪谈·每日上传               2   0.50   1.00   0.33    45.5
b29c9543a141   全网自主研究                169   0.52   0.86   0.26    29.4
63be879550de   记忆系统·每周优化               2   0.83   1.00   0.90    78.5
4d64c92af127   规则怪谈·每日8章              10   0.85   1.00   0.65    71.8
```

**慢性漏步**（被声明但多轮没真做）：

| job | 步骤 | 未做率 |
|---|---|---|
| 全网自主研究 | 第5步 commit 并 push 到 GitHub | **63%** |
| 全网自主研究 | 第3步 web_extract 深入 2-3 个关键页面 | 57% |
| 全网自主研究 | 第1步 web_search 搜索主题 | 57% |
| 规则怪谈·每日8章 | 第3步 写 8 章正文 | 30% |
| 规则怪谈·每日8章 | 第5步 同步台账 | 30% |
| 规则怪谈·每日上传 | 第4步 填章号 | **100%** |

**这些数字直接对上了已知故障**：
- 全网自主研究「commit/push 未做 63%」→ 对应 autonomous-self-improvement 技能里记的
  「连续 5 轮在调研+脚本都做完了，但 SKILL.md / 记录 / commit / 队列回写没做」——**工具调用上限截断**。
- 规则怪谈「同步台账未做 30%」→ 对应产物里明写「台账本轮还没同步」。
- 规则怪谈·每日上传「填章号 100% 未做」→ 对应记忆里的「填章号两位数会丢第一位」这个坑。

### 负控测试（26 项断言，全 PASS）

`plan_adherence_negative_test.py` 覆盖：
1. **中文输入** —— 中文 bigram 命中、stopword 剔除
2. **空输入 / 零命中** —— 空 prompt 不产出假步骤；无规则步骤标 unknown 且排除出分母
3. **重复项** —— 同输入两次判定一致（可回放）；重复步骤号去重
4. **真阳性 / 真阴性** —— 构造轨迹验证 done / missed
5. **`\uXXXX` 解码** —— 转义形态也能匹配
6. **交错执行** —— 写章→审计→写章 不被低估
7. **本机真实数据** —— 已知写了 9 章的轨迹必须报 done；已知没同步台账的必须报 missed
8. **报告口径** —— 全 unknown 时 PPC=0 但状态是 unknown（不是 missed）

---

## 四、怎么用这些数字（行动指南）

| 观察到的 | 诊断 | 动作 |
|---|---|---|
| PPC 高、PPF 低 | 每步都碰了但没做完 | 拆步骤粒度；检查是否有「改到一半」的产物 |
| PPC 低、POC 高 | 跳步骤（顺序对，覆盖不全） | 补漏步；考虑周期性重述计划（P1 结论 4） |
| POC 低 | 顺序乱 | 强制门禁；顺序对了但跳步仍要看 PPC |
| 步骤「未做率」长期 >50% | **慢性漂移** | 该步骤要么删除（结论 3：阶段与内化策略不匹配会降性能），要么上硬门禁 |
| 轨迹在**某步之后**整体 PPC 掉 | 上下文窗口压力（P1 违规主因之一） | 压缩/分阶段；把关键步骤前置 |

### 强制化设计（回应 P4）

想真让计划有约束力，按「判定与建议解耦」建三件套：

1. **判定器（确定性）**：本技能的 `plan_adherence_audit.py` 就是原型 ——
   规则 + 字符串匹配，零 LLM，可回放。
2. **门禁**：判定 `missed` 时**阻断**后续步骤（执行侧强制，不是 prompt 里祈祷）。
3. **建议（LLM）**：只有判定命中才调 LLM 出「下一步怎么纠偏」。

**反模式**：Periodic Advisor 式每步都问 LLM —— LIVEPLAN 实测**更贵且更差**。

---

## 五、边界与坑

- **不适用于单步合法性**（那属于 guardrail；见 `agent-tool-effect-semantics-2026`）。
- **规则表是本机特化的**：新 job / 新步骤标题需要补 `TOOL_RULES`；
  补完必须跑负控测试，并确认新步骤不是被通用规则抢走。
- **匹配的是「有没有做」，不是「做得好不好」**：质量维度走
  `agent-failure-attribution-2026` / `long-horizon-terminal-bench`。
- **自述 ≠ 轨迹**：本技能的整个存在理由就是不信自述。报告里永远以轨迹为准。
- **样本量**：本机很多 job 只有 2 轮，统计意义有限；169 轮的「全网自主研究」才够看趋势。

## 来源

- arXiv:2604.12147 — From Plan to Action: How Well Do Agents Follow the Plan? (Liu et al.)
- arXiv:2608.06701 — Online Monitoring and Corrective Steering of Programming Agents (LIVEPLAN, Hirzel et al.)
- arXiv:2608.17718 — Beyond Suspicious Steps: Ontological Trust in Long-Horizon Agents (He et al.)
- arXiv:2609.38108 — Do LLM Agents Execute the Plans They Declare? (Oota et al.)
- arXiv:2602.19008 — Canonical Path Deviation as a Causal Mechanism of Agent Failure (同族证据: 成功轮比失败轮更贴规范路径, +0.060 Jaccard, p<0.0001, n=488)
- arXiv:2606.22388 — PlanBench-XL: 长程工具生态里的 planning, 漂移常源于**模型没选回有用的工具**而非工具缺失
