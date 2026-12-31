---
name: agent-audit-denominator-2026
description: Use when auditing an agent's own history, computing reliability rates, or reviewing incident/failure counts over a period. Covers the missing-denominator trap (survivorship bias in audit corpora), marker false positives from prompt echoes, and expected-vs-observed-vs-retained denominators. Contains a runnable audit that measures local Hermes cron history.
triggers: [audit corpus, denominator, 生存者偏差, survivorship bias, 抽样偏差, 缺分母, 审计口径, incident count, 失败率统计, reliability rate, incident review, false positive rate, prompt echo, cron history audit, 自审偏差, 统计口径, 观测窗口]
owner: hermes-evolution
created: 2026-12-31
updated: 2026-12-31
tags: [survivorship-bias, denominator, audit-corpus, observability, silent-failure, cron, reliability-metrics]
related_work: skills/research/agent-failure-attribution-2026 (失败发生在哪一步/哪一层) / skills/research/agent-observation-fidelity-2026 (工具观测是否被裁剪) / skills/research/agent-correlated-failure-2026 (共同原因失效) / skills/research/agent-termination-gate-2026 (是否真完成) / skills/agent-engineering/autonomous-self-improvement (队列与收口纪律)
---

# 审计分母层 — 自审语料的生存者偏差

> 与既有技能的分工：
> - `agent-failure-attribution-2026`：**失败发生在哪一步、哪一层**（已发生的事怎么归因）。
> - `agent-observation-fidelity-2026`：**工具返回的内容有没有被裁剪/伪造**（单次观测保真度）。
> - `agent-termination-gate-2026`：**agent 是不是真的做完了**。
> - **本技能**：**你审计的那批数据，本身是不是全体**。
>
> 触发词：生存者偏差 / 缺分母 / 审计口径 / 失败率统计

---

## 0. 三条核心结论

> **① 自审语料几乎必然缺分母，而且缺口是机器自己造成的，不是人忘了。**
> 本机实测（2026-12-31，16 个 cron job，45 天窗口）：
> 调度承诺跑 **25,290** 次，执行账本只留住 **1,001** 条，磁盘上只剩 **611** 份产物。
> **7/16 个 job 的最早事故（2026-10-14 起）早于它自己留存的产物窗口（最晚 2026-12-31）**
> —— 失败被记进了计数器，但**证据被剪掉了**。
> 机器：`cron/jobs.py:3345 _CRON_OUTPUT_DEFAULT_KEEP = 50`（每 job 保留 50 份产物）。

> **② 朴素 grep 标记的假阳性率是 97.4%，而且"干净得可疑"。**
> 本机 613 份产物里，`grep CRON_FAILURE` 命中 **193** 份，**真失败只有 5** 份。
> 原因：cron prompt 模板被**原样回显进每一份产物**，所以字面量出现在每个文件里。
> → 真判据是「**独占一行的标记** 且 **在 `## Response` 之后**」。
>
> ★ **这是本轮最危险的一个坑**：我的审计器第一版漏了 `re.MULTILINE`，
> 于是报出「真实失败 0 起」——**一个看起来权威、实际全错的结论**。
> 是负控断言 I5（"必须能找到那 5 份已知真件"）把它抓出来的。

> **③ 「留存产物 > 账本行数」不是矛盾，是跨 job 挤占。**
> 全局执行账本 `MAX_TERMINAL_EXECUTIONS = 1000`（`cron/executions.py:33`）是**全局**的。
> 本机 **12/16 个 job** 出现「产物还在、账本行没了」。
> 高频 job（心跳采集 5 分钟一次、熔断 15 分钟一次）把低频 job 的行挤出去，
> 结果低频 job 的证据**和自己的记账脱钩** —— 谁都查不到它到底跑没跑。

---

## 1. 三种分母，必须分开报

任何「失败率 / 成功率 / 事故数」的统计，都要先声明分母是哪一个：

| 分母 | 定义 | 本机 45 天实测 | 谁在裁它 |
|---|---|---|---|
| **D_expected** | 调度**承诺**跑的次数（按 cron 表达式/间隔正推） | **25,290** | — |
| **D_observed** | 执行账本**记下**的行数 | **1,001** | `MAX_TERMINAL_EXECUTIONS=1000`（全局） |
| **D_retained** | 磁盘上**还在**的产物数 | **611** | `_CRON_OUTPUT_DEFAULT_KEEP=50`（每 job） |

**三个分母的比值就是信息本身：**

```
25,290 → 1,001 → 611
 100%     3.96%    2.42%      ← 实际可审计的样本只有承诺量的 2.4%
```

> **「97.6% 的运行没有留下任何可审计的痕迹」** —— 这不是故障率，这是**观测率**。
> 把它当成故障率来读，就会得出「一切正常」的错误结论。

### 1.1 本机逐 job 实测（45 天窗口）

| job | D_expected | D_observed | D_retained | 事故 | 标记假阳性率 | 证据被剪 |
|---|---|---|---|---|---|---|
| 进化心跳采集（5min） | 12960 | 524 | 50 | 2 | 0.00 | **YES** |
| NapCat在线状态监控（10min） | 6480 | 239 | 50 | 1 | 0.00 | **YES** |
| 模型熔断·主备自动切换（15min） | 4320 | 175 | 50 | 1 | 0.00 | **YES** |
| 小月·随机主动消息（120min） | 540 | 21 | 50 | 1 | 0.00 | **YES** |
| 全网自主研究（4h） | 270 | 11 | 50 | 9 | 1.00 | **YES** |
| Hermes 版本检测（6h） | 180 | 8 | 50 | 0 | 0.00 | - |
| Hermes自动升级（8h） | 135 | 5 | 50 | 14 | 0.00 | **YES** |
| Hermes系统健康巡检 | 135 | 5 | 50 | 1 | 0.00 | - |
| 自主进化日报（23:00） | 45 | 2 | 43 | 5 | 1.00 | - |
| M3每日健康检查 | 45 | 2 | 50 | 1 | 0.00 | **YES** |
| Daily Evolution Report | 45 | 2 | 38 | 4 | 1.00 | - |
| 规则怪谈·每日8章 | 45 | 2 | 15 | 9 | 0.62 | - |
| 规则怪谈·每日上传 | 45 | 2 | 6 | 1 | 1.00 | - |
| UAV Industry Daily Brief | 33 | 2 | 50 | 3 | 1.00 | - |
| 自主进化周报 | 6 | 0 | 5 | 1 | 1.00 | - |
| 记忆系统·每周优化 | 6 | 1 | 4 | 1 | 1.00 | - |

**注意 `Hermes自动升级`：14 起事故（全场最高），但留存产物只剩 50 份、
最早的在 2026-12-14，而事故从 2026-10-17 就开始了** —— 它的历史失败已经无法复盘。

### 1.2 为什么「留存 > 账本」是常态而不是 bug

`MAX_TERMINAL_EXECUTIONS = 1000` 是**全局**上限，`_prune_unlocked()` 按 `finished_at DESC`
保留最新 1000 条**终态**执行。本机 3 天内就写满 1000 行：
心跳采集（5min）+ 熔断（15min）+ NapCat（10min）三个高频 job 占了 **938/1001 = 93.6%**。
→ **低频 job 的记账被高频 job 挤掉，而它的产物还在磁盘上。**

**这不是 bug，是设计取舍**（记账表要小、要快）。
但**做审计时必须知道**：D_observed 对低频 job 是**不可信的下界**，
用它当分母算出来的失败率是**偏高的**（分母被削了）。

---

## 2. 标记假阳性：prompt 回显污染

每一份 cron 产物都包含 **完整回显的 prompt**，其中就写着：

```
FAILURE: If a delegated child fails and this cron run must be recorded as failed,
put [CRON_FAILURE] on the first line by itself, ...
```

所以 `grep -rl CRON_FAILURE` 命中的是**每一份**产物。

| 判据 | 语义 | 本机 45 天 |
|---|---|---|
| `grep CRON_FAILURE`（朴素） | 提到过字面量 | **193** |
| 字面量**独占一行** 且在 `## Response` **之后** | agent 真的报了这个失败 | **5** |
| 假阳性率 | | **97.41%** |

> ★ **通用教训：审计自己产生的语料时，prompt 模板会污染每一个字面量匹配。**
> 凡是用字面量 grep 统计自己产物里的标记，必须先扣掉「回显」。
> 这个坑在本机已经**反复**咬过人：`autonomous-self-improvement` 技能里早就写了
> 「标准 prompt 模板自带 `[CRON_FAILURE]` 字面量，全文 grep 会 100% 假阳性」——
> 但本轮我第一版审计器**还是**踩了同一个坑（还多踩了一个 `re.M` 的坑）。

---

## 3. 论文支撑（三个来源，互补）

### 3.1 arXiv:2610.11754 — M4「存活漂移」

把「自我改进循环的输出代理奖励」可能引入的六种漂移命名，其中 **M4 = Survivorship drift**：

> "Failed, timed-out, cancelled or never-started units disappear from denominators,
> and convenient retries re-enter as fresh successes. **A retry loop is not itself the fault**:
> retries bias the estimate only when the accounting omits attempts, so that a retried unit is
> counted once as a success rather than as one expected unit carrying several attempts.
> Where attempts are recorded against a locked denominator, repeated retries are visible and
> the denominator does not move; where they are not, the default reporting path
> **silently selects on survival**."

对应的可检查属性 **P2 = Expected-run denominators**：

> "The contract emits an expected-run manifest before execution. If 24 arm–seed jobs are intended
> and 20 succeed, the execution ledger must account for **all 24**, including the failures and any
> authorized transitions; **retries do not enlarge it**. A judge that reads only the 20 reported
> results may find them internally consistent."

★ **本技能的三分母就是 P2 的落地**：D_expected 就是那个 "expected-run manifest"，
D_observed 是 ledger 实际记的，D_retained 是「只有 20 份结果可读」的那个 judge 视角。

★ **论文给的关键区分**：「重试本身不是缺陷，**记账漏掉尝试次数**才是缺陷」。
本机 `cron_incidents` 用 `error_sig` 归并同一类错误（同一 job + 同一归一化错误 → 同一 incident id），
所以**重复发生算 1 起**——这正是 P2 说的「retries do not enlarge the denominator」。
→ **本机的 incident 计数口径本身是对的，坏的是产物留存窗口，不是计数。**

### 3.2 arXiv:2606.14589 — §8「surviving-silence bias」

一个跑了 8 周、40 个 job 的生产 LLM agent runtime 的纵向研究，作者**自己**指出了这个偏差：

> "selection requires a *completed* postmortem, so **failures still silent today are by construction
> absent** (we discuss this surviving-silence bias in §8)."

> "The corpus contains only failures that *stopped* being silent. Failures silent at study end
> are absent by construction; **the latency distribution is therefore right-censored,
> and the true tail is unknown** — a point that argues for, not against, the paper's thesis."

同文的三条本机可对照的发现：

| 论文发现 | 本机对照 |
|---|---|
| 约 **70%** 的静默失败最终由**人眼看产品**发现，单元测试/健康检查全程绿 | 本机 7/16 job 的失败证据被剪 → **自动化审计根本发现不了**，只能靠人翻残留产物 |
| 治理层 **0% ex-ante 预防 / 87% ex-post 回归阻断** | 本机 `cron_incidents` 全是 `resolved`（55/55）→ **只会事后记账，不会事前拦截** |
| 事件延迟 13 小时 ~ 60 天，**与失败机制相关而非代码复杂度** | 本机 `Hermes自动升级` 最早事故 2026-10-17，产物只留到 2026-12-14 → **延迟 58 天的尾部完全不可见** |
| 最长潜伏的失败长在**组件接缝**（部署拓扑、跨脚本契约、观测者-被观测者耦合） | 本机高频 job 挤掉低频 job 的账本行 = **接缝** |

★ **本轮最有价值的一条迁移**：「surviving-silence bias」不是"论文的局限"，
它是**可以直接复制的检测项** —— 「我审计的语料里，有多少是『还在沉默』的？」
本机的答案：**7/16 job 有事故比留存窗口更早**。

### 3.3 MLSysBook Vol.3 Ch.13 — 未决试验必须留在分母里

> "Once the observation window closes, incomplete, timed-out, or unresolvable trials
> **must still remain in the evaluation denominator under a declared rule**, because dropping them
> changes the underlying population being measured. Unless a contract declares otherwise, this chapter
> applies a single default. **An unresolved trial stays in the count and is not accepted**,
> so a point estimate of the accepted fraction treats it as a non-acceptance."

> "Simply discarding uncompleted tasks introduces **severe survivorship bias**, skewing results
> toward trivial tasks that execute rapidly and pass without contention."

★ **直接可执行**：把「未决」当**非接受**（不是排除、不是成功）。
本机对应：产物被剪 = 未决试验，但默认路径把它**排除**了 → 正好是它警告的那一种。

同章的「双指标」原则也适用：**outcome 指标和 cost 指标必须各自声明自己的分母**，
「一个维度的有利结果不能替代另一个维度的缺失证据」。

---

## 4. 落地规则（可直接执行）

### 4.1 报任何率之前，先声明三件事

1. **分母是什么**：`D_expected` / `D_observed` / `D_retained`，三者选一并写明。
2. **未决怎么处理**：留在分母且算非接受（默认），或按预设规则排除并报两个界。
3. **观测率是多少**：`D_retained / D_expected`。低于 90% 就必须在结论里带一句
   「本结论基于 X% 的样本」。

### 4.2 判失败标记，不能用字面量 grep

```
真失败 = 字面量独占一行  AND  出现在 '## Response' 之后
```
本机实测：朴素 grep **193** → 真件 **5**，假阳性 **97.41%**。

### 4.3 「审计语料比被审计对象还老」= 必须报警

如果 `最早事故时间 < 最早留存产物时间`，说明**证据被机器剪了但计数还在**。
→ 这类事故**无法复盘**，任何基于产物的复盘报告都是不完整的。

### 4.4 高频 job 会挤掉低频 job 的记账

本机 3 天内 1001 行账本被 3 个高频 job 占掉 93.6%。
→ 做审计时，**D_observed 对低频 job 不可信**，要么用 D_expected + 留存产物反推，
要么先修记账表的设计（**按 job 分表**或**按 job 保底配额**）。

### 4.5 落地到本机的三个具体动作

| 动作 | 依据 | 状态 |
|---|---|---|
| 审计脚本读**保留上限的源码常量**（不硬编码），上游改了就跟着改 | 避免审计器过时 | ✅ 已实现 |
| 产物留存从 50 提到能覆盖一个完整审计周期 | 7/16 job 证据被剪 | ⏳ 需改 `cron.output_retention`（**需用户批准**，见 §6） |
| 记账表按 job 分表 / 给低频 job 保底配额 | 12/16 job 被挤占 | ⏳ 上游改动 |

---

## 5. 脚本（本机可跑）

```bash
cd ~/dotfiles/skills/research/agent-audit-denominator-2026/scripts

# 人读报告
python3 denominator_audit.py

# 机器可读
python3 denominator_audit.py --json

# 换窗口（默认 45 天）
python3 denominator_audit.py --window 30

# 负控（35 项断言：构造反例 + 变异真实数据 + 真实安装不变量）
python3 denominator_audit_negative_test.py
```

两个脚本都是**只读**（sqlite 用 `mode=ro`），不写被审计的目录。
`denominator_audit.py --out <path>` 写报告时走 `safe_write.py`（原子写）。

### 5.1 审计器输出的 finding 类型

| kind | 含义 |
|---|---|
| `evidence_pruned` | 事故比留存窗口更早 → 证据被剪、计数还在 |
| `ledger_undercount` | D_observed < D_expected → 账本没留住承诺过的运行 |
| `ledger_evicted` | D_retained > D_observed → 产物还在、账本行被别的 job 挤掉 |
| `retention_saturated` | 留存数已达上限 → 更早的都没了 |
| `marker_false_positive` | 字面量 grep 的假阳性率 > 50% |

### 5.2 写这类审计器踩过的坑（本轮实测）

| 坑 | 症状 | 正确做法 |
|---|---|---|
| **漏 `re.MULTILINE`** | 报告「真实失败 0 起」，实际有 5 起 —— **静默的全错结论** | 独占一行的正则必须 `re.M`；**负控必须断言"能找到已知真件"** |
| **把 prompt 回显当失败** | 假阳性率 97.4% | 只认 `## Response` 之后的独占行 |
| **闭区间 cron 展开** | 1 天窗口算成 7 次（应 6 次） | 窗口用**半开** `[start, end)` |
| **naive 计数口径含混** | 「提到字面量」和「独占一行」混用 → 假阳性率算错 | 三个量分开：`mentioned` / `real` / `fp_rate` |
| **把「留存 > 账本」当 bug 修** | 会掩盖真实的跨 job 挤占 | 它是**发现项**，不是不变量；不变量是「必须被报出来」 |
| **不变量断言写反** | 断言 `retained <= observed`，而真实系统就是会违反 | 断言**「违反必须被报」**，而不是断言「违反不存在」 |

> ★ **通用教训（第三版了）：「0 发现」这种干净结论，必须配变异测试才算数。**
> 本轮第一版审计器跑出「0 真实失败」，**看起来完美**——但那是 `re.M` 漏了，
> 它连 5 份已知真件都没找到。
> → **负控里那条「必须能找到已知真件」（I5）才是真正的救命断言。**
> 构造反例只能证明逻辑对，**变异/已知真件才能证明链路通**。

---

## 6. 需要用户批准的两件事（cron 无人值守时改不了）

1. **`git push`**：cron 模式下被审批守卫拦住（`approvals.cron_mode: approve` 才能放行）。
   → 提交留在本地 `main` 分支等用户推。
2. **调大产物留存**：`cron.output_retention` 从默认 50 提到能覆盖一个完整审计周期
   （本机 45 天窗口需要 ≥ 每天 2 次 × 45 ≈ 90 份，建议 200）。
   → 改 `~/.hermes/config.yaml` 的 `cron.output_retention`，属于用户配置变更。

---

## 7. 来源

- arXiv:2610.11754 — What Output-Only Review Cannot Verify
  （M4 survivorship drift / P2 expected-run denominators / Appendix D 实现台账）
- arXiv:2606.14589 — When Errors Become Narratives: A Longitudinal Taxonomy of Silent Failures
  in a Production LLM Agent Runtime（§8 surviving-silence bias；70% 人眼发现率；
  0% ex-ante / 87% ex-post；13h–60d 延迟分布；接缝效应）
- MLSysBook Vol.3 Ch.13 Agent Evaluation
  （未决试验必须留在分母、严重生存者偏差、outcome/cost 各自声明分母）
- 本机源码：`~/.hermes/hermes-agent/cron/jobs.py:3345`（`_CRON_OUTPUT_DEFAULT_KEEP=50`）、
  `~/.hermes/hermes-agent/cron/executions.py:33`（`MAX_TERMINAL_EXECUTIONS=1000`）
