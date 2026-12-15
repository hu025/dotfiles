---
name: swo-structured-workflow-optimization
description: SWO — 结构化工作流自优化（arXiv:2612.06334）。用「失败聚类→可编辑表面选择→跨轮优化记忆」三件套约束 meta-agent 改 agent，比无约束自优化多拿 21pp Pass^1。
description_zh: SWO 结构化工作流自优化：失败证据统一三分类、四类 editable surface 强制选址、三文档跨轮优化记忆。self-harness 的「工程化」分支——把该给 optimizer 看的东西结构化。
triggers: [SWO, Structured Workflow Optimization, 结构化工作流优化, self-improving agent, 自优化, self-optimization, meta-agent, meta-optimizer, editable surface, 可编辑表面, failure clustering, 失败聚类, 优化记忆, optimization ledger, revision log, 工作流优化, workflow optimization, Pass^1, tau-bench, VitaBench, 自我改进, 自我修复]
owner: hermes-evolution
updated: 2026-12-15
tags: [agentic-ai, self-improvement, meta-agent, workflow-optimization, failure-diagnosis, harness-design]
---

# SWO — Structured Workflow Optimization（结构化工作流自优化）

> 论文：arXiv:2612.06334（Columbia + Cresta AI，NeurIPS 2026 Meta-Agent Workshop）
> 与 `research/self-harness` 的关系：Self-Harness 讲「同一模型自提案 + 9 surface + 回归门」，
> SWO 讲「**给 optimizer 的上下文该怎么结构化**」——失败证据、可干预空间、历史记忆三件套。
> 两者可叠加：Self-Harness 的提案约束 × SWO 的上下文结构。

---

## 0. 一句话核心

> **自优化不可靠，不是因为优化模型不够强，而是因为 optimizer 看到的输入是「一个总分 + 一堆原始轨迹」。**
> 同一 LLM、同样预算，只把输入换成「结构化失败聚类 + 显式可编辑表面 + 三文档历史」，
> 就能拿到 +21.0pp Pass^1（Telecom，31.0→52.0 vs 基线仅 +4.6），而且 **token 还更少**
> （多域 -17.4% ~ -27.3% 优化 token）。

---

## 1. 无约束自优化的三个病灶（论文诊断）

| # | 病灶 | 表现 |
|---|------|------|
| 1 | **失败归因不可靠**（incorrect failure attribution） | 从原始轨迹自己编解释 → 同类失败诊断不一致，有的类别永远没人管 |
| 2 | **可编辑面太大太杂**（large heterogeneous surface） | 不像 prompt 优化有固定搜索空间；于是 optimizer 习惯性「再加一条 prompt 指令」，从不碰路由/工具/代码 |
| 3 | **跨轮无追踪**（no consistent cross-iteration tracking） | 不记上次改了什么没效 → 反复提等价修改，或把上一轮有效的改动又改回去 |

→ 对应解法：**结构化失败证据 F**、**显式可编辑表面 U**、**跨轮优化记忆 H**，即 Z=(F,U,H)。

---

## 2. 三件套（可直接照抄）

### 2.1 结构化失败诊断 F

**不要让 meta-agent 自己聚类**。先由确定性规则把 evaluator 的 native category + 解释文本
归一化成 canonical cluster id，再映射到统一的**三分类**：

| 分类 | 含义 | 例子（τ-bench 映射） |
|------|------|---------------------|
| **ACTION** | 工具/API 用法错 | 漏调用（ACTION_MISSED）、选错工具、参数非法、SEARCH_QUERY |
| **STATE** | 任务/环境结果错 | DB 写错、ENV_ASSERTION、持久化值不对、ORDER_* 类 |
| **TRAJECTORY** | 交互过程错 | 缺沟通（COMM_MISSED）、路由/步序错、违反 policy、过早结束、COMM_END |

同 cluster 的失败聚成一个 `F_k`，每个 cluster 让 meta-agent 给一条
**根因假设 h_k**（含：症状 + 证据 + 假设根因 + 候选干预）。

★ **三分类的价值是跨 benchmark 可迁移**——不同 evaluator 的原生标签都能投影到这三维，
所以这套诊断词表可以直接搬到别的 eval 集上。

### 2.2 显式可编辑表面 U（四类，强制先选址）

```
U = { U_scaffold, U_prompt, U_tool, U_code }
```

| Surface | 装什么 | 改它的后果 |
|---------|--------|-----------|
| **scaffold** | 结构组织与控制流：sub-agent 拆分、路由、升级路径、transfer 目标、工具声明 | 影响面最大（全局） |
| **prompt** | 各组件的自然语言指令：步骤顺序、澄清行为、重试逻辑、边界情况、护栏条件 | 局部 |
| **tool** | 工具如何暴露：名字、参数 schema、可用动作、接口定义 | 局部 |
| **code** | 工具背后的确定性可执行逻辑：参数处理、返回值、状态更新、错误路径 | 局部 |

流程是**先选面、再改**：
`u_k = M_select-surface(h_k, A, U)` → `δ_k = M_repair(h_k, u_k, A)`。

★ 论文给的判据示例，直接能用：
- 「evaluator 期望的 tool 名字和 workflow 里声明的名字不一样」→ 改 **tool/scaffold**，别再往 prompt 里加一句
- 「路由发生在有效信息收集完之前」→ 改 **prompt 或控制流** 更合适

论文实测的分布：多数修在 **policy/prompt 与 routing** 面上，tool 接口与 code 面较少。

### 2.3 跨轮优化记忆 H（三份文档，不是聊天历史）

不要保留多轮 meta-agent 对话上下文，改成三份结构化制品：

| 文档 | 记什么 |
|------|--------|
| **Optimization ledger**（H_traj，append-only） | 每轮：基线分、本轮修的优先级、修后分、Δ |
| **Evaluation design report**（H_plan） | 每轮评测状态：pass rate、失败 clusters、候选修法、排序后的待办 backlog、本轮选定干预 |
| **Revision log**（H_evidence） | 每次改动的实现级证据：哪个 cluster→哪些用例、根因假设、具体文件/配置改动、前后评测证据 |

作用：跳过已证明无效的修法、避免提等价修改、发现后一轮引入的回归、保住前一轮实测有效的改动。

---

## 3. 主循环（Algorithm 1 白话版）

```
t=0: H = ∅
for t in 0..T-1:
    E_t = evaluate(A_t, D)                    # 全量评测
    if 停止条件: return A_t                    # 预算用完 / 无可行动失败 / Pass1 连续两轮没涨且
                                              # 本轮没有新干预
    F_t = cluster_failures(E_t)               # 确定性规则聚类 + 三分类
    {h_k} = M_diag(F_t, A_t)                  # 逐 cluster 根因假设
    选一个优先 cluster F_k*
    u = M_select_surface(h_k*, A_t, U)        # 先选面
    δ = M_repair(h_k*, u, A_t, H_t)           # 再改（带历史）
    A_{t+1} = apply(A_t, δ)
    E_{t+1} = evaluate(A_{t+1}, D)
    H_{t+1} = update_history(H_t, δ, E_t, E_{t+1})
```

评估规范：每轮做 **3 次独立交互 trial**，报 **Pass^1 / Pass^3**（不是单次运气分）。

---

## 4. 实测数字（要引用必须带域带模型）

主表（GPT-5.4 Nano，τ²-bench）：

| 域 | 无 SWO | 有 SWO | 差 |
|----|--------|--------|-----|
| Airline | 50.0→51.2 (+1.2) | 50.0→54.0 (+4.0) | +2.8 |
| Retail | 43.6→49.5 (+5.9) | 43.6→59.4 (+15.8) | +9.9 |
| **Telecom** | 31.0→35.6 (+4.6) | 31.0→**52.0** (+21.0) | **+16.4** |
| Banking-Knowledge | 2.7→3.4 (+0.7) | 2.7→4.2 (+1.5) | 仍极低 |

Kimi K2.6 同样每域都更好，且无 SWO 在 Retail/Banking 上 **Pass^3 还会掉**
（-0.9 / -2.1），SWO 则 +5.3 / +3.3 → **SWO 更适合看稳定性，不只是均值**。

VitaBench：无 SWO 在 Delivery 反而 Pass^1 从 16.7 **掉到 11.0**（-5.7），
SWO +6.0 且只用 3 轮；OTA 域 token 从 892.7M → **524.7M**（同时分数还更高）。

**收敛更快**：SWO 常常 5 轮就封顶（基线要 10 轮），且 token 更省。

### 组件消融（Airline / Telecom, GPT-5.4 Nano）

- **拿掉失败分析（F）= 掉最多**：Telecom 终值 0.515 → **0.215**（几乎回退到没优化）
- 拿掉 surface guidance：0.515 → 0.475
- 拿掉历史日志：0.515 → 0.460
- **三者互补，缺一不可**；F 是地基

---

## 5. 两个必须记住的反面证据

1. **SWO 也会先跌后涨**：A.1 里第 1 轮改取消策略把 0.5003 打到 0.4567（-4.36pp），
   第 2 轮改修改策略才回到 0.4722，第 3 轮换**架构（routing）**才 0.4910，第 4-5 轮 0.5122→0.5420。
   → **单看第 1 轮的跌就否掉方案 = 错过第 3 轮的换架构决策**。真正的信号是
   「第 2 轮之后还知道换 surface」，这正是 H 的作用。
2. **子能力过拟合真实存在**：只用 30 题训练、20 题 held-out，整题 Pass^1 +0.100
   （0.283→0.383），REFUSE/VERIFY 0.667→0.833，BOOKING 0.25→0.75，
   **但一条为「修改类失败」写的规则把 held-out MODIFY 从 0.571 打到 0.429**（-14.2pp），
   全量优化时那条规则后来被回滚。→ **必须有 held-out 门 + 要能回滚**。

---

## 6. 移植到 Hermes / 自进化流程的映射

| SWO | Hermes 里对应 |
|-----|----------------|
| A = (S,P,T,C) | SOUL.md / skills 文本 / tool schema / 脚本代码 |
| U_prompt | `~/.hermes/SOUL.md`、SKILL.md 正文 |
| U_scaffold | cron job 组合、subagent 分工、skill 路由（该不该 delegate） |
| U_tool | tool schema、skill 的 frontmatter triggers（决定“被检索到”） |
| U_code | `agent_core.py`、各 `scripts/*.py`、gate 脚本 |
| H_ledger | agent_core 的 improve 记录 / dotfiles commit 历史 |
| H_plan | research_queue / weekly 报告 |
| H_evidence | dotfiles commit diff + 技能里的「踩过的坑」 |

**可执行改进点**

1. **诊断先做确定性聚类再喂模型**：cron 失败日志别整段丢给模型，
   先按「失败类型（ACTION/STATE/TRAJECTORY）+ 归一化错误签名」分组，每组一条根因假设。
2. **改之前先报「这是哪个 surface」**：写进改进提案模板，逼自己别一律加 prompt。
3. **三文档台账**：`improve` 每次记 baseline 分 / 改了什么 / 改后分 / Δ；
   落盘成 append-only 的 ledger，别散在日志里。
4. **回归门要有 held-out**：除了「目标场景修好了」，还要有「别的场景没变差」的检查。
   本轮技能里第 5 节那条 MODIFY 回归就是没门的代价。
5. **停止条件**：Pass^1 连续两轮不涨且无新干预 → 停；别无限烧轮次。

---

## 7. 来源

- 论文 PDF（含 Appendix A.1/A.2）：https://arxiv.org/pdf/2612.06334v1
- arXiv abs：https://arxiv.org/abs/2612.06334
- NeurIPS 2026 Meta-Agent Workshop：https://neurips.cc/virtual/2026/loc/sydney/169862
- 厂商博客（可直接引用的白话版）：https://cresta.com/blog/self-improving-conductor
- 第三方 research brief（含对上轮跌/回归的批评性分析）：
  https://github.com/Marontis/agentic-engineering/blob/master/research-briefs/swo-structured-workflow-optimization-self-improving-agents.md
- 作者主页：https://yunyuntsai.github.io/
