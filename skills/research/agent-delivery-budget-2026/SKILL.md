---
name: agent-delivery-budget-2026
description: 主动投递预算层审计 —— agent 主动推送的静默时段/撞车/配额/对账缺口。
version: "1.0"
author: saber
tags: [agent, cron, delivery, notification-fatigue, audit]
related_skills: [agent-retention-economics-2026, agent-audit-denominator-2026, hermes-ops-playbook]
---

# 主动投递预算层（agent-delivery-budget-2026）

## When to Use

- 审计 cron / agent 主动推送的**量**与**时机**：静默时段投递、跨 job 撞车、每日配额
- 怀疑「用户收到的消息比 agent 以为的多/少」时
- 决定要不要加 `quiet_hours` / `deliver_min_gap` / `daily_delivery_budget` 这类门禁之前
- 任何「agent 舰队要不要合并通知」的讨论

## When NOT to Use

- 消息**内容**质量问题（那是 prompt / 写作质量，不是投递预算）
- 单个 session 内部的工具调用频次（那是 context / token 预算，见 `agent-context-compression-policy`）
- 用户主动发起的对话（不是「主动投递」）

---

## 一、这个平面在管什么

一个 agent 舰队（多个 cron job）每轮都可能把结果推给用户。
**投递预算层**管的是三件事：

1. **时机** —— 推送落在用户静默时段吗？
2. **密度** —— 同一时间窗里有几份报告同时到？
3. **总量** —— 一天推多少条？有没有配额？

它和相邻平面的分工：

| 平面 | 管什么 | 谁负责 |
|---|---|---|
| **投递预算层（本技能）** | 推给用户多少条、什么时候推 | gateway 投递缝隙 |
| `agent-retention-economics-2026` | 证据留多少、怎么压 | state.db 保留 |
| `agent-audit-denominator-2026` | 统计的分母对不对 | 审计口径 |
| `agent-finops` | token 花多少钱 | 计费 |

> **投递是最后一公里，也是唯一用户能直接感知的一环。**
> 前面所有 agent 都跑对了，最后一公里把 10 份报告在 23:00 一起推给用户，
> 效果和「什么都没做」差不多。

---

## 二、本机实测结论（2026-01-02，16 个现役 cron job）

### 2.1 三个门禁**全部缺失**（配置键 / 源码符号 / CLI 子命令 三面交叉验证均为 0 命中）

| 缺失机制 | 搜过的键 | 后果 |
|---|---|---|
| `quiet_hours_delivery_gate` | `quiet_start_hour` / `quiet_end_hour` / `quiet_hours` | 静默时段投递无法被拦 |
| `cross_job_delivery_coalescing` | `deliver_min_gap` / `notification_digest` / `coalesce_deliveries` | 跨 job 撞车无法被合并 |
| `daily_delivery_budget` | `daily_delivery_budget` / `max_deliveries_per_day` | 每日投递量无上限 |

> ★ **先 grep 配置键再断言能力缺失。** `quiet_period` 在 Hermes 源码里能搜到，
> 但那是 `hermes_cli/mem_trim.py` 的空闲队列和 Telegram 冲突恢复，
> **和投递门禁无关** —— 是假命中。断言「本机没有 X」之前必须排除这类同名不同义的命中。

### 2.2 静默时段投递：**29%（45/155）**，且大部分是**排程决定的结构性事实**

```
job                            schedule        投递  静默时段  占比
0f5beb5eb306  自主进化日报      0 23 * * *       26      24    92%   ← 排程就在 23:00
0a7843dc81c7  自主进化周报      0 23 * * 0        4       2    50%   ← 排程就在 23:00
b29c9543a141  全网自主研究      0 */4 * * *      45      16    36%   ← 每 4h，夜间必中
```

> ★ **区分「偶发撞上静默时段」和「排程本来就在静默时段」。**
> 前者是噪声，后者是**设计缺陷**：`0 23 * * *` 的日报 92% 的投递必然落在静默时段，
> 加门禁只会让它 100% 失败 —— 正确做法是**改排程**，不是加抑制。

### 2.3 脚本 job（`no_agent`）的投递是 agent 视图的**盲区**：43%（119/274）

4 个 `no_agent` job 产出 119 份有 stdout 且投递到用户的产物：
`0216d7f57a0c`(50) / `afaad6cc6467`(50) / `63db3cbf3be8`(12) / `80cabe914aad`(7)。
它们**没有 Response 段**，任何只读 agent 运行产物的审计器都完全看不见它们。

其中 **48%（57/119）落在静默时段**，最严重的是 `0216d7f57a0c`（`0 22 * * *`，48/50）。

### 2.4 ★ 最关键的一条：只读运行台账会把投递量**低估一个数量级**

| 数据面 | 性质 | 投递 | 静默 | suppressed |
|---|---|---|---|---|
| `cron/output/*.md` | agent **自述**的产物 | 155 | 0 | — |
| `cron/executions.db` | **机器记录**（投递缝隙落账） | 34 | — | **966** |

台账里 1001 次执行有 **966 次 `delivery_outcome='suppressed'`（97%）** ——
这些是 `no_agent` 脚本 job 的空 stdout / `wakeAgent=false`。
它们在运行台账视图里**既不是投递也不是静默，而是根本不存在**。

> ★ **只读运行台账会把「静默预算使用率」算成 100%（实为 0/155）。**
> 不是 agent 不会沉默，是**你看的那个面上没有沉默这个概念**。

**★ 两个面的时间戳语义不同，不能按时间戳 join：**

| 面 | 时间戳语义 | 实测 |
|---|---|---|
| run-doc 文件名 | **结束**时刻 | 命中 ledger `finished_at` 6/50 |
| ledger `started_at` | **开始**时刻 | 命中 ledger `started_at` 0/50 |

→ 必须按 **job + 交付结果**聚合，不能按时间戳对齐。

### 2.5 台账保留裁剪让各 job 的观测窗口**长度不一**：0.17 天 ~ 67 天

`cron/jobs.py:_CRON_OUTPUT_DEFAULT_KEEP = 50` —— 每个 job 只留最新 50 份产物。
高频 job（`*/5`、`*/15`）只覆盖**半天**，低频 job 覆盖**几十天**。

> ★ **跨 job 的比率（占比 / 撞车率）分母里混着不同长度的观测窗口 → 不可直接比。**
> 「这个 job 投递占比高」可能是「它的窗口短」造成的假象。

---

## 三、审计器

```bash
# 只读审计（默认只统计仍在 jobs.json 里的现役 job）
python3 ~/.hermes/skills/research/agent-delivery-budget-2026/scripts/delivery_budget_audit.py

# JSON 输出
python3 .../delivery_budget_audit.py --json

# 调参：静默时段 / 撞车簇间隔
python3 .../delivery_budget_audit.py --quiet-start 23 --quiet-end 8 --cluster-minutes 15

# 负控（103 项断言）
python3 .../test_delivery_budget_audit.py
```

### 8 条 finding

| ID | 判什么 | 严重度 |
|---|---|---|
| `D0_retention_censoring` | 台账被保留策略截尾 → 观测窗口不均 | medium |
| `D0b_dead_job_ledger_excluded` | 已删除 job 的历史台账（已剔除） | info |
| `D1_quiet_window_delivery` | 静默时段投递 | medium |
| `D2_cross_job_delivery_cluster` | 跨 job 撞车簇 | medium |
| `D3_silent_budget_unused` | 从未使用 `[SILENT]` 的 job | low |
| `D4_near_duplicate_cross_job` | 同日跨 job 内容重复 | info |
| `D5_missing_delivery_gates` | 三个投递门禁的缺失 | **high** |
| `D6_script_job_delivery_blind_spot` | 脚本 job 的投递盲区 | **high** |
| `D7_script_job_quiet_window_delivery` | 脚本 job 的静默时段投递 | medium |
| `D8_ledger_vs_rundoc_reconciliation` | **两个数据面的对账** | **high** |

---

## 四、抄来的设计（文献 → 本机可落地）

### 4.1 Context Graph（arXiv:2607.07721）

**Proactivity Score** 排序 + Surfacing Layer 的**去重 / cooldown / digest**：

> 「if the same entity has already generated a surfaced notification within a cooldown
> window **W = 4 hours**, the new notification is suppressed unless severity has increased.
> Multiple insights for the same user sharing a common entity neighborhood are batched
> into a digest, reducing cognitive load.」
> —— **判据：severity 提升时豁免 cooldown**（不是无条件压制）

> 「A rule may fire on dozens of entities simultaneously; indiscriminate notification
> creates alert fatigue, **which is worse than no proactivity at all**.」

→ 本机对应：`D2_cross_job_delivery_cluster` 的 13 个撞车簇就是「同一天多个 job 同时到」。
对应的可落地形态是 **`deliver_min_gap`（跨 job 最小投递间隔）+ digest（合并成一条）**。

### 4.2 Jagarin / DAWN（arXiv:2603.05069）

> 「**Sending a nudge when the user will not respond is worse than not sending it** —
> it accelerates notification fatigue.」
> 「if twenty institutions each deploy a per-app agent, all twenty independently decide when
> to interrupt the user — **with no coordination and no global interrupt budget**.」

→ 这正是本机 13 个跨 job 撞车簇的成因：**16 个 job 各自独立决定什么时候打扰用户，
没有任何全局打断预算**。DAWN 的做法是四信号加权（最优行动窗口 / 参与度预测 / 延迟代价 /
跨任务批处理共振）+ **每任务自适应阈值**，而不是固定时间窗。

### 4.3 主动通知的「预算感知路由」（arXiv:2605.16264）

> 「A **Budget-Aware Router** decides, using the three-criterion framework, whether the
> user-item-context tuple justifies the LLM pathway or a template fallback.」
> 「A **Diversity and Frequency Control Layer** prevents fatigue;
> a **Send-Time Optimization Bandit** determines delivery timing.」

→ **投递预算应该是一个独立的门禁层，而不是塞进每个 job 的 prompt。**
本机 16 个 job 各写各的 prompt，没有一个地方能回答「今天还能推几条」。

---

## 五、可落地的动作（本机）

### 立即可做（改排程，不改代码）

1. **`0f5beb5eb306` 自主进化日报 `0 23 * * *` → 改到早上**（92% 落在静默时段）。
2. **`0a7843dc81c7` 自主进化周报 `0 23 * * 0` → 同上**（50%）。
3. **`0216d7f57a0c` M3每日健康检查 `0 22 * * *` → 白天**（48/50 落在静默时段）。

> 排程改到白天 = 静默时段投递直接归零，**不需要任何新代码**。
> 这比加一个会拦掉 92% 自身投递的门禁更有效。

### 需要写代码（三个门禁）

| 门禁 | 建议实现位置 | 判据 |
|---|---|---|
| `quiet_hours_delivery_gate` | `cron/delivery_outcome.py` 的投递缝隙 | 落账前判 `in_quiet_window(finished_at)` |
| `cross_job_delivery_coalescing` | 投递队列层 | 距上次投递 < N 分钟 → digest 或延后 |
| `daily_delivery_budget` | 同上 | 按天计数，超额 → 合并进日报 |

**Severity 豁免**：照 Context Graph 的做法 —— **故障类投递豁免 cooldown**。
`cron.failure_repeat_alert_hours` 已经在做「失败重发冷却」，但它管的是
「同一个故障别反复重发」，不是「别和别的 job 撞车」。

---

## 六、审计这个平面时踩过的坑（可迁移）

### ★ 坑 1：静默判定必须**借真源**，不能自己重写一份「看起来差不多」的规则

初版用自造正则 `^\s*\[?(SILENT|NO_REPLY|NO REPLY)\]?\s*$`，
只认首行/末行独占一行的英文标记。Hermes 的真实实现
（`gateway/response_filters.py:is_autonomous_silence_response`）还认：

- 中文标记：`[静默]` / `静默` / `[沉默]` / `沉默`
- 裸标记：`SILENT`（不带方括号）
- **传输损坏形**：`[SLENT]` / `[SLIENT]` / `[ SILENT ]` / `[S` / `[SIL` / `[`
  （那是 Hermes 从 265 条真实 cron 回复里复现出来的形态）
- **前缀式**：`[SILENT] 本轮无新发现`（开头是标记即可，不是整行独占）

**17 个构造探针里 11 个不一致，且全部是「把静默当成投递」= 假投递。**

> ★ **真实数据上 0 不一致 ≠ 规则对。**
> 本机 156 份产物恰好 0 不一致，因为本机 agent 一直用标准 `[SILENT]`。
> **是探针暴露了它，不是数据暴露了它。**
> → 现在审计器直接 `import` Hermes 的实现（`_load_hermes_silence_matcher()`），
> 借不到才退回近似规则（宁可多判静默，也不要制造假投递）。

### ★ 坑 2：cron 表达式要**逐分钟枚举**，不要当小时列表解析

初版把表达式当成「小时列表」，只认 `*/n` 小时与逗号 → 11 个本机真实表达式 **4 个估错**：

| 表达式 | 初版 | 真值 | 错在哪 |
|---|---|---|---|
| `*/15 * * * *` | 1 | 96 | 只看小时字段，漏了分钟字段 |
| `*/5 * * * *` | 1 | 288 | 同上 |
| `0 * * * *` | 1 | 24 | 「每小时」被当成「每天 1 次」 |
| `0 0 * * 0` | 0.714 | 0.143 | 星期过滤因子被乘成 5/7 |

修正成「枚举一天 24×60 分钟 + 日/星期/月字段比例」。
**修正过程又被负控抓到第二个 bug**：`*/15` 的 step 没生效（当成 `*`）+ 结果多除了 24
→ 负控直接报 11/11 全错。

> **枚举法的好处：错法一定会被「真值表」当场抓住。**

### ★ 坑 3：负控失败时**先怀疑自己的 fixture**

初版 C3 断言写的是「簇间隔收紧 → 跨 job 簇数不变或变多」。
实测 base=13 / mut=0 报 FAIL。但**方向是反的**：
簇的定义 = 相邻间隔 ≤ gap 即合并，gap 收紧 → 合并变少 → 跨 job 簇**变少**。

> 这是「负控失败」与「审计器有 bug」必须区分清楚的经典案例。
> 改成**单调性不变量**（gap 越大 → 跨 job 簇越多，直到饱和）才既对又通用。

### ★ 坑 4：两个数据面的时间戳语义不同 → 不能 join

run-doc 文件名 = **结束**时刻，ledger `started_at` = **开始**时刻。
本机 agent job 单轮跑 10~23 分钟 —— 按 `started_at` join **一条都配不上**（0/50）。

### ★ 坑 5：`deliver=local` 的 job 不算用户可见投递

分子分母必须同口径。只统计**用户可见**（`deliver` 不含 `local`/`none`）的投递，
否则会出现「分子 > 分母」。

---

## 七、部署

```bash
# 运行时真相是 ~/.hermes/skills/，不是 repo
cp -r ~/dotfiles/skills/research/agent-delivery-budget-2026/. \
      ~/.hermes/skills/research/agent-delivery-budget-2026/
```

验收：
1. `python3 .../delivery_budget_audit.py` 跑通，输出 8 条 finding
2. `python3 .../test_delivery_budget_audit.py` → **103 PASS / 0 FAIL**
3. `skill_view(name="agent-delivery-budget-2026")` 成功

### 负控结构（103 项）

| 层 | 项数 | 作用 |
|---|---|---|
| A 构造反例 | 12 | 证明分类/判定逻辑对（合成台账） |
| B 真实安装已知阳性 | 6 | 证明审计链路在本机真数据上通 |
| C 变异真实数据 | 5 | 改数据 → 结果必须翻（证明因果） |
| D 通用不变量 | 14 | 不针对任何已知 bug，只要求数字自洽 |
| E 修复项回归 | 17 | 4 个真 bug 的回归断言 |
| F 新增不变量 | 4 | 跨面一致性 / 幂等 / 死 job 不出现 |

---

## 八、来源

- https://arxiv.org/pdf/2607.07721 — Context Graphs for Proactive Enterprise Agents（cooldown W=4h / digest / severity 豁免 / Proactivity Score）
- https://arxiv.org/pdf/2603.05069 — Jagarin: Three-Layer Architecture for Hibernating Personal Duty Agents（DAWN 四信号 / 无全局打断预算）
- https://arxiv.org/pdf/2605.16264 — LLM-Based Intelligent Notification Composition（Budget-Aware Router / Diversity-Frequency Control）
- https://dl.acm.org/doi/10.1145/3801619.3801624 — Proactive Interoperable Multi-Agent Assistant（RL 自适应 confidence 阈值抗通知疲劳）
- 本机源码：`~/.hermes/hermes-agent/cron/scheduler.py`、`cron/delivery_outcome.py`、`cron/delivery_queue.py`、`cron/output_retention.py`、`cron/jobs.py`、`gateway/response_filters.py`
