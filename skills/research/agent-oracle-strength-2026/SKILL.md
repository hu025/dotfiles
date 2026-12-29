---
name: agent-oracle-strength-2026
description: 判定器自身的判别力审计 — 审计器/门禁/负控脚本是否真的在验证（断言强度分级、oracle anchoring 自比较、fail-open 退出码不可达、拒绝点存活率）。Use when you write or review an auditor/gate/negative-control script, when a gate reports findings but the caller sees success, when 0 findings might mean the auditor read nothing, or when you need to know which refusals no test covers.
trigger: 断言强度 / assertion strength / oracle strength / 判别力 / vacuous pass / 空转断言 / 同义反复断言 / tautology / oracle anchoring / 自比较 / fail-open / 门禁退出码 / 拒绝点存活率 / refusal site liveness / 审计器自证 / 负控覆盖 / discriminating power
version: "1.0"
author: saber
tags: [agent, audit, verification, oracle, mutation-testing, quality-gate, cron, audit]
related_skills:
  - agent-termination-gate-2026
  - agent-plan-adherence-2026
  - agent-observation-fidelity-2026
  - agent-schema-contract-drift-2026
  - agent-reliability-calibration-2026
  - autonomous-self-improvement
---

# 判定器自身的判别力层 (Oracle Strength Layer)

研究主题：**审计器/门禁/负控这一层本身有没有判别力** —— 「有没有问题」由一个判定器决定，
所以必须审计**判定器**，不能只信它的结论。

## When to Use

- 写完一个审计器/门禁脚本后，问「它真的能检出问题吗」
- 门禁报了 finding，但调用方（cron / shell）看到的是 exit 0
- 审计器在真实安装上跑出「0 finding」——可能不是没问题，是**它根本没读到数据**
- 负控脚本存在，但不知道它到底覆盖了被测对象的哪些判定点
- 看到 `assert True`、`x == x`、`len(x) > 0` 这类**空转断言**

## 与既有技能的分工

| 技能 | 测什么 |
|---|---|
| `agent-termination-gate-2026` | agent 有没有在目标验证完成后才停 |
| `agent-plan-adherence-2026` | agent 有没有按自己声明的计划做 |
| `agent-observation-fidelity-2026` | 工具观测有没有被失真（无结果 vs 失败） |
| `agent-schema-contract-drift-2026` | 硬编码的 schema 漂了没有 |
| **本技能** | **判定器自己有没有判别力**（断言强度 / 自比较 / 退出码不可达 / 拒绝点无覆盖） |

前三项测**被判定对象**，本项测**判定器**。层级不同，不可互相替代。

---

## 核心框架（2026 五篇论文）

### 1. 断言强度五级（arXiv:2612.22284「Do AI-Generated Tests Verify Anything?」）

| 级别 | 判据 | 能抓什么错 |
|---|---|---|
| assertion-free | 跑了代码但没断言 | 什么都抓不到 |
| tautology | `assert True` / `x == x` | 什么都抓不到 |
| weak | 只查存在：`is not None` / `not in` / `len(x) > 0` | 抓不到**值错但存在** |
| mock | 只查 mock 调用次数 | 抓不到行为错 |
| value | 比较具体期望值 | 这才叫验证 |

论文核心数字：
- **最高 30% 的断言只检查「值存在」**
- 工业项目里 **7–14%（Python）到 68.5%（Kotlin）的测试断言的是被测代码自己产出的值**
- **全行覆盖但零 mutant 被杀的文件很常见** → 覆盖率与变异测试在「空洞处」互相矛盾
- 变异测试全量跑 **35–88 分钟**，CI 只跑增量 → 成本是最大的障碍

### 2. oracle anchoring（arXiv:2608.17214「Oracles That Cannot Fail」）

> **期望值如果来自被测系统本身，比较会被精确抵消 → oracle 永不失败。**

- **spec-anchored**：期望值由被测系统**外部**固定（字面量、独立来源）→ 会失败
- **state-anchored**：期望值从被测系统**内部流出** → 故障移动测量与期望时一起，比较恒等

判据（★ 本机实现口径）：**两侧归一化后完全相同 ⇒ state-anchored**。
「两侧出现同名标识符」**不算** state —— `A.fingerprint(e1) == A.fingerprint(e2)`
是两个**不同**输入，是完全正常的判别断言。

论文另一个反直觉结论：**断言数量与断言覆盖率的相关性，和变异测出的有效性是反的**。

### 3. 拒绝点存活率 / refusal-site liveness（arXiv:2608.26183）

把 verifier 的「拒绝点」逐个删掉，看测试还绿不绿：

- 该 verifier 有 **112 个拒绝点，75 个删掉后测试全绿（0.330）**
- 专门写来证明「它能拒绝」的 16 个 fixture，只覆盖 10 个拒绝点（结构上限 16/112）
- 系统性做拒绝点 liveness 测试后：0.330 → **0.941 → 1.000**
- 而「把外部审计发现的 bug 做回归测试」这一臂：**0.330 → 0.345，几乎没动**（空结果）
- **作者自己记录：「我自己的测量工具 7 次在什么都没测的情况下报成功，其中 4 个就是为检测这类问题造的，有 1 个还返回了完美的 1.000」**

### 4. agent 写的测试普遍没有 oracle 信号（arXiv:2606.18168）

- 样本：**86,156 个 agent 写的 test-file patch，33,596 个 PR，2,807 个仓库，5 种 coding agent**
- **80.2% 的 test patch 只有弱断言或没有断言信号**
- 强 oracle 的 PR **合并率反而更低**（raw merge rate），但在控制 agent / PR 大小 / 仓库热度 / 任务类型 / 语言后，
  **强 oracle 显著提升合并概率（OR = 1.28, p < 0.001）**
- **「有 test 文件」不等于「有验证强度」** —— 质量门禁按 test 文件数算会高估

### 5. 构造级盲区指标（arXiv:2610.32548 BlindSpotEval）

- 3 个指标：Boundary-Value Adequacy / Control-Flow Adequacy / **Oracle Strength**
- Oracle Strength 的算法：**变异返回值与异常行为，看断言能不能检出**
- 关键：给「碰巧抛异常导致崩溃」的测试**不给分**（incidental kills no credits）
- 实测：null / 负数 / 空参数覆盖率只有 **34.8% / 23.8% / 38.8%**，而 boolean 平均 >93%
- **happy-path bias** 在 LLM 写的测试和人工写的测试里同样存在
- **15.6% 的测试失败源于断言写错** → 覆盖率不能证明 oracle 正确

---

## 本机实测（2026-12-29，脚本 `scripts/oracle_strength_audit.py`）

扫描范围：本机**自己写的**脚本（`~/.hermes/scripts`、`~/.hermes/skills/research`、
`~/.hermes/self-improvement`、`~/.hermes/novels`、`~/dotfiles/skills/research`），
**排除 vendored 第三方技能语料**（red-teaming / OWASP / microsoft-office / comfyui 等）与
逐字节镜像副本目录 `skills/research/research/`。

### 第一版：42 条 P0，其中大半是假阳性

初版把**任何** `main()` 恒 `return 0` 的脚本都报成 fail-open，
结果把建书、登录、发消息、跑 pipeline 这些**动作脚本**混进来。
**动作脚本用退出码表达失败本来就不对，但那是设计选择，不是 fail-open 缺陷。**

修正后判据收紧为两条**同时**成立：
1. 脚本是**判定器**（名字匹配 `audit|lint|gate|verify|check|prefilter|negative_test|self_check`）
   —— 它的产出是「有没有问题」的判定，不是副作用；
2. **它的退出码真的被人消费**（`$?` / `&&` / `||` / `check_call` / `returncode` / `rc !=`）
   —— 或它本身就是负控（负控的退出码就是契约）。

### 结论数据

| 指标 | 数值 |
|---|---|
| 受管脚本 | 199 |
| 判定点（check/assert/raise/exit） | 566 |
| 强度分布 | value 393 / unknown 121 / weak 45 / tautology 7 → **修正后 tautology 0** |
| 锚定分布 | spec 302 / unknown 230 / state 34 → **修正后 state 0（初版 34 条全是假阳性）** |
| (被测, 负控) 配对 | 27 组（其中 10 组在 `~/dotfiles` 有镜像副本） |
| **拒绝点存活率** | **66 有覆盖 / 64 无覆盖** |

**本机真实存在的 4 类问题：**

1. **P0 fail-open 门禁**（修正后剩真问题）：门禁报了 finding，调用方按 exit code 看永远看到成功。
2. **P1 无覆盖的拒绝点**：负控全绿时，审计器的这些判定点**可以悄悄不再报这一类问题而没人发现**。
   最严重的两组：
   - `agent-observation-fidelity-2026`：`obs_fidelity_audit.py` **0/2 覆盖**
   - `agent-resource-fencing-2026`：`cron_resource_audit.py` **0/5 覆盖**（配 `test_resource_lease.py`）
     和 **1/5 覆盖**（配 `test_cron_resource_audit.py`）
   - `agent-termination-gate-2026`：**2/6**
3. **P1 weak 断言 45 处**：只查存在（`is not None` / `not in` / `len > 0`），抓不到「值错但存在」。
4. **基线不是绿的负控**（工具自身失效）：`agent-reliance-calibration-2026` 的负控在真实环境**基线就是红的**，
   `clarify_channel_audit` 的负控也有 1 项永久失败 → 这些配对**无法测存活率**。

---

## 落地方法

### 写门禁脚本的硬规则

1. **退出码必须可达**：结尾必须是 `raise SystemExit(main())`（或 `sys.exit(main())`），
   且 `main()` 在失败路径返回**非零**。裸写 `main()` = 退出码恒 0。
2. **禁止空转断言**：`assert True`、`x == x`、`len(x) > 0` 一律不算验证。
   要么比具体期望值，要么换一个真的能失败的断言。
3. **期望值不许从被测对象流出**：oracle 期望必须来自**被测对象之外**的固定来源。
4. **每写一个拒绝点，配一个能杀死它的负控**：这是唯一能证明「审计器还活着」的方式。
   新增 `findings.append(...)` / `return False` / `raise` 时，同步在负控里加对应断言。

### 跑审计器

```bash
cd ~/.hermes/skills/research/agent-oracle-strength-2026/scripts
python3 oracle_strength_audit.py            # 全量
python3 oracle_strength_audit.py --json     # 机器可读（报告落在 ~/.hermes/cache/oracle_strength_report.json）
python3 oracle_strength_negative_test.py    # 负控（35 项断言，必须全 PASS）
```

退出码：0 = 没有 P0；1 = 存在 P0（fail-open 门禁）。

### 存活率测量的三个工程约束

1. **基线 / 变异 / 还原必须放不同目录**：放同一目录会被一起扫到，数字对不上
   （2026-12-28 契约漂移审计器踩过：base=0 mut=3，因为两个文件都在 tmp 里）。
2. **每轮变体用独立临时目录**：本审计器每次变体都 `copytree` 一份再跑，跑完即删。
3. **基线必须绿**：基线红 = 负控自身失效，这一组**不可测**，要单独标记
   （`status: baseline_not_green`），不能算进存活率分母。

---

## 三条通用教训

1. **「0 finding」不能自证**：要么真没问题，要么判定器没读到数据 —— 两种输出完全一样。
   **必须配变异测试**（改坏真实数据 → 必须报出）才能证伪。
2. **审计器必须被审计**：一个报 43 条其中只有 8 条是真问题的审计器，
   会让人直接关掉它 —— **那等于把防护拆了，比没有防护更糟**。
   本技能初版假阳性率 74%，修正后降到 0（正反两路负控逐条逼出来的）。
3. **判据要落在「可观察的证据面」上**：
   「fail-open」不是「main() 有没有 return 0」，而是「**退出码有没有人消费**」；
   「oracle anchoring」不是「两边有没有同名标识符」，而是「**两边是不是同一个东西**」。

> 判定器是判定器，判错会给看起来很权威的错误结论。
> 所以每个判定器都要配一个**对它自己的负控**。

---

## 来源

- arXiv:2612.22284 — Do AI-Generated Tests Verify Anything?（断言强度五级、30% 只查存在）
- arXiv:2608.17214 — Oracles That Cannot Fail: Anchoring and the Expectation That Moves With the Fault
- arXiv:2608.26183 — Four Ways to Forge a Bundle My Own Verifier Calls Clean（refusal-site liveness）
- arXiv:2606.18168 — All Smoke, No Alarm: Oracle Signals in Agent-Authored Test Code（80.2% 弱/无 oracle）
- arXiv:2610.32548 — Beyond Coverage and Mutation: A Blind-Spot Analysis of LLM-Generated Unit Tests
