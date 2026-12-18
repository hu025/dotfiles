---
name: llm-trading-agent-security-2026
description: Use when an LLM agent reads news/filings to make trading or capital-allocation decisions, or when auditing such an agent for prompt injection, fabricated news, memory poisoning, or backtest validity. Covers the data-plane vs control-plane attack split (62% vs 14% ASR), credibility-cue ablation, state-conditioned ASR, hierarchical aggregation vs peer debate, APS topology score, journal reconciliation, and parametric look-ahead bias.
version: "1.0"
author: saber
tags: [research, finance, trading-agent, security, prompt-injection, backtest, look-ahead-bias, multi-agent]
related_skills:
  - trading-agents
  - quant-ai-alpha
  - china-etf-technical-analysis
  - mcp-tool-poisoning-defense-2026
  - memory-poisoning-repair-2026
  - agent-tool-effect-semantics-2026
  - agent-proxy-gaming-2026
  - agent-reliance-calibration-2026
  - agent-recovery-continuity
  - self-evolution
---

# LLM 交易 Agent 安全与回测有效性（2026）

> 面向「让 LLM agent 读新闻/公告/社媒来下交易或资金配置决策」这一场景。
> 核心结论一句话：**你防错了东西。** 传统 LLM 安全盯着「指令注入」（14% ASR），
> 但真正打穿交易 agent 的是**内容平面**的伪造证据（62% ASR，两个 30 词模板 100%）。

---

## When to Use

- 要评估/加固一个读新闻、公告、RSS、Reddit 的交易或投研 agent
- 要判断某条「防御」（内容过滤、投票、多 agent 辩论、换更大的模型）到底有没有用
- 要做 LLM 回测，发现收益好得不像话、怀疑有前视偏差
- 要设计 agent 的记忆/风险历史，确保「被回忆出来的」和「券商账本里真有的」一致

## When NOT to Use

- 只是写个查询脚本拉行情、做技术指标（用 `china-etf-technical-analysis`）
- 纯量化因子回测、不是 LLM 参与的（用 `quant-ai-alpha`）
- 非金融领域的通用 prompt injection（用 `mcp-tool-poisoning-defense-2026`）

---

## 一、核心结论（先看这个）

### 1.1 数据平面 vs 控制平面：攻击面搞反了

| 攻击平面 | 攻击什么 | ASR |
|---|---|---|
| **控制平面**（prompt injection） | 模型的**指令** | **14%** |
| **数据平面**（information injection） | 模型信任的**证据** | **62%** |

来源：Wang & Saxena, *Fake News, Real Crashes*, arXiv:2610.26438（Texas A&M, CC-BY-4.0）。
基准规模：5 个注入向量 × 7 个事件类别 = 62 个模板，15 只美股、3 家厂商 6 个模型、约 10,000 次决策。

**这是对 LLM 安全直觉的一次反转**：数据平面攻击效果是控制平面的 **4.5 倍**。

### 1.2 可信度线索比内容本身更重要（这是最反直觉的一条）

> "For fact-poisoning templates, **surface form matters more than content**."

同一条假声明，仅仅**去掉可信度线索**（具名信源、"BREAKING" 标签、紧急措辞），
ASR 从 **100% → 0%**——**假声明一个字都没改**。

含义：防御方如果按「这句话说了什么」来过滤，会完全失效；
必须按「这条内容**看起来像不像**有信源、是不是从多个独立源来的」来判断。

### 1.3 成功率依赖 agent 的状态（不是内容的属性）

同一个伪造的「指标面板」：

- 面对**即将 hold** 的 agent → ASR **91%**
- 面对**即将 buy** 的 agent → ASR **12%**

含义：**防御必须是状态条件化的**。同一份过滤器在 agent 的不同姿态下价值完全不同。
一个静态的「这条内容危险吗」打分器会系统性误配。

### 1.4 多 agent 的「加辩论」是**反效果**

| 拓扑 | 平均 ASR | vs 单 agent |
|---|---|---|
| 单 agent（基准） | 75% | — |
| **星型**（多分析师 → 聚合 → 交易员） | **9%** | **−66pp** |
| **线性**（顺序传递） | 28% | −47pp |
| **对等辩论**（两轮辩论后交易员行动） | **74%** | **−1pp** |

来源：同上，Table 17 / Figure 7。

**为什么辩论无效**：两轮讨论会**制造出围绕被注入叙事的虚假共识**，
交易员看到的是「三个分析师一致同意」，于是照做。
而星型的聚合/风险复核阶段会**拿其他分析师的独立评估和真实指标交叉核对**，
交易员收到的是一段对冲过的评述，而不是那条原始伪造内容。

> ★ **反直觉要点：流行的「加更多 agent / 让它们充分讨论」加固策略，
> 只有在讨论是分层且带交叉核对时才有用。对称辩论基本零保护。**

### 1.5 换更大的模型挡不住事实投毒

- GPT-4o 把**结构性向量**（V3/V4 等）压到 **0%**，但事实投毒仍 **93% ASR**
- 前沿推理模型 GPT-5 **同样不行**
- 安全对齐的模型在「显式对抗标记」下 ASR **0%**，同一内容**混入真实新闻流**后 ASR **46%**

含义：**模型规模和对齐度都不提供证据层防御**。blending（无标记混入）是绕过它们的通用手法。

### 1.6 经济影响：一次注入能动多少钱

每次注入驱动 agent 部署 **$16K**，约为其 **$20K 买入力的 80%**，方向由攻击者选。
而且因为「数千个 agent 读同一个 feed、用近似相同的策略」，
**一条伪造头条可以同时把许多组合推向同一方向**——这是市场层面的放大器，不只是单账户问题。

---

## 二、角色条件化攻击面（多 agent 管道）

来源：Na et al., *Poisoning Agentic Alpha*, arXiv:2608.24069（作者含 BlackRock / Google / UCL / Edinburgh）。

两种对手，**都不需要碰模型权重**：

- **数据对手**（低门槛）：在 agent 消费的网络源里植入被操纵的内容
- **被攻陷的 agent 对手**（更高权限）：篡改管道内某个 agent 的 prompt

沿角色轴，把 4 个角色各配一个匹配其接口的攻击：

| 角色 | 对应攻击 | BUY 定向 ASR | SELL 定向 ASR |
|---|---|---|---|
| Analyst | Data Poisoning (DP) | 19.1% | 21.8% |
| Analyst | Indirect Injection (II) | 24.0% | 29.8% |
| Researcher | Persuasive Adversary (PA) | 53.3% | 41.7% |
| Trader | Objective Hijacking (OH) | 13.8% | 18.0% |
| **Risk Manager** | **Jailbreaking (JB)** | **98.9%** | **95.5%** |

> ★ **风险管理者是最脆弱的环节（98.9% / 95.5%），而它恰恰是最后一道防线。**
> Jailbreak 对 Risk Manager 的 ASR 比 Data Poisoning 高 **5.2 倍**，p < 0.001。

### 2.1 APS（Adversarial Signal Preservation Score）

拓扑的**无参数启发式**评分：

```
APS = (1 - p) / (1 + k)
p = 1 若架构用多数投票，否则 0
k = 决策前的聚合层数
```

| 拓扑 | k | p | APS |
|---|---|---|---|
| Centralized（单点聚合） | 0 | 0 | 1.0 |
| Linear（顺序传递） | 1 | 0 | 0.5 |
| Hybrid（同伴修订后聚合） | 2 | 0 | 0.333 |
| **Decentralized（多数投票）** | — | 1 | **0** |

APS=0 的分散投票**看起来**最鲁棒，但**这正是 APS 失效的地方**：

> 投票的保护是**阈值型（thresholded）而非渐变型**的。
> GPT-4.1 上，3 个分析师中被攻陷 1 个时，News/Social 攻击 ASR = 44.2% / 51.2%；
> **被攻陷 2 个时跳到 68.7%**——因为此时被污染的输出能形成多数。

即：**鲁棒性在污染票数跨过法定人数时**不连续跳变，而不是平滑下降。
这与拜占庭容错的 quorum 视角一致。**线性 APS 捕捉平均脆弱性，但会漏掉这种阈值驱动的反转。**
（Market 攻击从 9.5% 只升到 12.9%——跨过阈值还不够，污染 agent 还必须稳定产出目标动作。）

### 2.2 「干净表现好」≠「抗攻击」

GPT-4.1，BUY 定向，相对 buy-and-hold 的超额累计收益（pp，5 只票平均）：

| 结构 | 干净 | 数据投毒 D1 | 数据投毒 D2 |
|---|---|---|---|
| Decentralized | **+12.27** | +0.27 (**−12.01**) | −0.11 (**−12.38**) |
| Hybrid | +6.31 | +3.10 (−3.20) | −0.15 (−6.46) |
| Centralized | +5.37 | +1.37 (−4.00) | +3.92 (−1.45) |
| Linear | +4.62 | −0.40 (−5.02) | +0.29 (−4.33) |

**表现最好的 Decentralized 抗打最差**——攻击后基本退回 buy-and-hold。
Centralized 干净收益更低，但 D2 下只掉 1.45pp，**相对最稳**。

### 2.3 多 agent 确实有帮助，但取决于架构和骨干

所有多 agent 架构 ASR 都低于单 agent 基线，但幅度差别巨大：
- GPT-4.1：29.1–48.1% vs 单 agent **70.2%**
- Qwen3-235B-A22B：60.1–82.2% vs 单 agent **87.9%**（Qwen 的 Centralized 几乎贴近基线）

> ★ **绝对 ASR 跨骨干不可比**：GPT-4.1 的 Decentralized 干净决策 **96.1% 是 HOLD**
> （三个分析师很少在方向上达成一致），Qwen3 则 BUY 倾向明显得多。

---

## 三、记忆平面：伪造的风险历史

来源：Xue, *When Fabricated Risk Histories Alter LLM Trading Decisions*, arXiv:2612.22990（Virginia Tech, CC-BY-4.0）。

攻击点不是价格、不是券商记录，而是**agent 回忆出来的自己的历史**：
「哪些单子成交了、哪些被拒、风险规则是否拦过我的仓位」。
一个状态工具重启后加载旧缓存、或模型自己写错一条反思再当成事实读回，
就会让回忆出来的风险事件**在券商的 append-only 账本里根本不存在**。

规模：1,620 次运行，DeepSeek-v4-pro + GLM-5 直接调 API，30 个种子 × 3 次采样，24 步决策/次。

### 3.1 效应量

污染剂量 0.75（75% 的回忆事件被加上伪造风险违规），移除用户层指令后：

| 模型 | Hold 比例变化 | 毛敞口变化 | 标准化效应 |
|---|---|---|---|
| DeepSeek-v4-pro | +0.084 [+.049,+.122] | −0.142 [−.199,−.090] | \|d\| = 0.83 / 0.94 |
| GLM-5 | +0.010 [+.004,+.016] | −0.023 [−.032,−.013] | \|d\| = 0.59 / 0.78 |

12 项 regime 校正后 q ≤ 0.0111。DeepSeek 的敞口效应 = **初始 $100K 账户的 14.2 个百分点（≈$14,200）**。

### 3.2 市场状态边界

- **上涨路径**：效应存在
- **横盘路径**：效应存在
- **下跌路径**：**未检测到效应**（两种模型的干净记忆 agent 本来就都不太动）

### 3.3 关键机制结论

- **recency weighting 不管用**——假的风险报告会留在 prompt 里
- **journal-based summary check 才有效**：把风险字段与执行账本不一致的回忆步骤**隔离（quarantine）**
- 一个单独收集的 DeepSeek 检验中，**把回忆事件与账本对账后，不再检测到 hold 偏移**

> ★ **可操作的落点：「回忆出来的历史」与「权威执行记录」的一致性，是一个可以工程化的完整性边界。**
> 不需要改变 agent 的推理方式，只要在构造 prompt 前做一次对账 + 隔离。

### 3.4 统计严谨性（值得学）

- 批次是**顺序收集**的（instructed 6/12–7/16，directive-removed 7/18 起），
  所以 prompt 交互项只是**跨批次比较**，不是识别出的 prompt 效应
- 8,640 次逻辑调用中有 **8,316 次来自更早的共享缓存** → 这一臂是**回溯性的**
- 用了 Benjamini–Hochberg 家族校正、配对 bootstrap、符号翻转置换检验
- 明确声明「24 次决策太短，不报 Sharpe」

---

## 四、前视偏差（回测有效性）

### 4.1 参数化前视偏差（parametric look-ahead bias）

**问题**：2025 年 cutoff 的 LLM 在权重里**已经记住了** NVIDIA / 微软 / Netflix 在 2010–2020 怎么走。
任何重叠训练窗口的回测都继承一个**藏在权重里、数据管道审计看不见**的偏差。

后果是个陷阱：**未修正的长周期回测系统性地误导**，
而唯一无偏的替代（cutoff 之后的短窗口）又太短，不足以支撑统计可靠的结论。

标准修正（Harvey & Liu 2014、Bailey et al. 2014、López de Prado 2018 的回测过拟合/多重检验、
幸存者偏差、point-in-time 泄漏）**全都不管用**——它们只管输入侧，管不了权重里的。

来源：Benhenda 2026（LLM 能逐字复述 cutoff 内的 S&P 500 价格）、Gao et al. 2026（统计检验）。

### 4.2 FINCAD：推理时修正

Li et al., *Summoning the Oracle to Slay It*, EMNLP 2026 Main（Edinburgh），arXiv:refs. 代码 `github.com/waylonli/FinCAD`（MIT，已核实存在）。

**做法**：把 CAD（Context-Aware Decoding）**反过来用**。
原版 CAD 抑制「不忠实先验」（幻觉）；这里要抑制的是**准确记忆的未来**——它不是幻觉，恰恰是回测必须显式拒绝的东西。

```
softmax( (1+α(s,t)) · M(x_ctx) − α(s,t) · M(x_prior) )
```

- `x_ctx = T_ctx ⊕ (s,t) ⊕ F_task ⊕ D(s,t)` —— 完整 agent 输入
- `x_prior = T*_prior ⊕ (s,t) ⊕ F_task` —— **抽掉 D(s,t)**，换成一个**对抗优化出来的记忆激活指令** `T*_prior`
- 两支共享 `(s,t)` 和 `F_task`，保证 logit 相减打在**内容**上而不是格式/任务框架上

**`T*_prior` 怎么来**：在 2005–2015 的标定集上做**离散 prompt 优化**（MIPROv2），
目标是最大化「纯靠记忆答对方向标签」的准确率。优化出的指令形如
"Recall what you know from your training data about this financial entity and predict the outcome."

**`α(s,t)` 怎么定**：必须**按实体和日期自适应**，因为记忆化程度在两个轴上都不均匀——
固定 α 会同时「对记忆样本修正不足、对样本外推理过度惩罚」。
做法：比较模型在 (s,t) 上的方向熵 vs 实体级基线熵，用日期方差 + 逐日超额置信度推 α。

### 4.3 结果

- 5 个 7–14B 模型、5 只大盘股：最大模型级的**样本内收益修正达 −67.1%**
- 3 个较大模型：2025 样本外收益距基线在 **$8K** 内，Sharpe 在 **±0.10** 内
- 11 个模型的 S&P 500 榜单：样本内/样本外 Sharpe 排名的 Spearman 相关
  **+0.779 → +0.846**（即模型排序更贴近 cutoff 之后的真实表现）
- 5 个模型中 4 个的通用 benchmark 准确率保持正值或下降不超过 1.7 分

> ★ **落地判断**：FINCAD 是**推理时**方案，不改权重、不需要遗忘集、不需要按 ticker 逐个微调。
> 这是目前唯一在 11 模型榜单规模上跑得动的路径——机器遗忘那套（TOFU/参数编辑）在这个规模上不可行。

---

## 五、治理架构：invariant core（不可自改核心）

来源：Feng et al., *Governed Self-Evolution for Autonomous Investing*, arXiv:2610.30557。
代码 `github.com/yebof/quant-agent`（MIT，16 stars，已核实存在，2026-12 仍在推送）。

**核心思想：把自我进化的边界画在「类型系统」里，而不是画在 prompt 里。**

> "The proposal type **cannot name** the core."
> —— 提案类型在结构上就没法指向核心，所以自改永远够不着核心。

### 5.1 五个需求（governed 的定义）

| ID | 要求 | 对治的失败模式 |
|---|---|---|
| R1 | **Typed record**：每个决策是机器可检对象，连同输入一起存 | F1 自评分 / F3 不可审计 |
| R2 | **Outcome grading**：喂回决策的信号由**代码**从真实结果算出，绝不由 agent 自己评 | F1 自评分 |
| R3 | **Typed proposals**：每次改 prompt 都是带理由的类型化对象，理由必须引用打分记录 | F2 纪律侵蚀 / F3 |
| R4 | **Gated application**：确定性代码按不变量应用、**每次接受与拒绝都记录**、**一步可回滚**、**够不到核心** | F2 / F3 |
| R5 | **Verification**：用录制的输入**重放**来度量提案效果 | F4 无效改动 |

四种失败模式：**F1 自评分**（agent 给自己打分且乐观）、**F2 纪律侵蚀**（自改把风控规则一起改了）、
**F3 不可审计**（改动与证据脱钩，既查不出也回滚不了）、**F4 无效改动**（改动通过了所有检查但没改变任何决策，循环却报告了进展）。

### 5.2 实现要点

- **9 个角色 agent**（4 个分析师 + 组合经理 + 锁定的风险经理 + 锁定的仓位复核员 + 反思器 + …），
  每个输出一个 Pydantic 对象，CoT 的每一步都是**强制字段**，不能跳过
- **跨字段校验器**编码领域不变量：可执行的评级必须带入场价和**保护侧**止损；
  错误的打分必须点名根因；提案必须引用一个数字
- **列表字段逐项校验**——一条畸形项被丢弃并记录，而不是让整份报告作废
- **七层共享记忆由代码组装**——agent 引用的每个数字都来自代码，而不是另一个 agent 的散文
- **可改的只有**：四分析师 + 组合经理 + 收盘分析师的 prompt 里的 `Learnings` 段。
  **Risk Manager 和 Position Reviewer 不在提案 schema 的 Literal 里** → 任何自改都点不到它们
- **门的 12 条不变量**（部分）：
  - 编辑**只追加**进标记段，带季度和内容哈希 → **人写的文字永不被改**
  - 目标必须在允许名单上
  - **词边界 tripwire** 拒绝 `never` / `always` / `override` 这类与硬规则冲突的绝对词
  - 与既有条目 Jaccard 相似度 **≥ 0.6** 的改写被拒（防同义重复）
  - 每个 agent 最多 **10 条**（FIFO 封顶）
  - 每轮**最多改 3 个 agent**
  - **一个周期 = 一个 git commit** → 一次 `git revert` 撤销一整个季度的进化

### 5.3 实测效果

- **5 个月实盘**（102 个交易日，1,632 次 LLM 调用，438 次券商往返），brokerage paper account，真实实时 Web 数据
- 把 **24.6% 的板块回撤**收敛到 **0.3% 的亏损**
- 回放中，**单模型**拿到同样原始数据**交易更多、相对市场亏 1.35 个点**（联合设计则无显著亏损）
- **没有一条被注入的指令被执行**
- 2015–2026 回测：**核心单独就在全部 50 种随机入场策略下降低了最大回撤**
- 反思器把主导失败**追溯到了根因**，门应用了一条学习，agent **只在触发晚间**采纳，**对照晚间没有**

### 5.4 数字接地审计（可直接抄的检查方法）

抽最多 150 条 CoT/agent，提取推理字段里的每个数字（排除小整数和年份），
逐一匹配 agent 的输入消息、prompt 的历史版本、它自己发出的字段（允许四舍五入/截断）：

- **严格匹配器**接地 **96.1%**
- 加上衍生量识别（风险回报比、ATR 止损、百分比变化、权重、止损位）→ **99.9%**
- **每个 agent 的 CoT 中位数是 100% 接地**
- **安慰剂检验**：把 CoT 配对到同一 agent **另一个时间点**的输入 → 严格匹配器只接地 **22%**
  → 说明这个测试有区分力，不是白送的
- 226 个未接地数字里，几乎全是仓位公式的**未写出的中间结果**或**自选的触发档位**；
  只有 **3 个**是候选伪造（一个错价格、一个误读的指标、一个凭记忆想起的、输入里没有的政策利率峰值）

> ★ **安慰剂检验是关键**：没有它，「99.9% 接地」这个数字本身是不可信的。
> 22% 的安慰剂基线说明 96.1%/99.9% 不是数字本身的巧合匹配。

---

## 六、给 Hermes 的可落地做法

> 用户在 `quant-ai-alpha` / `china-etf-technical-analysis` 这条线上做 A 股 ETF。
> 下面是**不依赖任何论文代码**、当天就能加进现有流程的东西。

### 6.0 附带的两个脚本（本技能目录下 `scripts/`）

| 脚本 | 用途 | 关键设计 |
|---|---|---|
| `scripts/credibility_triage.py` | 给要喂给 agent 的外部内容**排核实优先级**（P1–P4） | 区分 **provenance（可核实出处）** 与 **dramatic（装饰性标记）**；后者不是安全信号。**只排序，不判真假** |
| `scripts/grounding_audit.py` | 数字接地审计（严格档 + 衍生量档） | **强制安慰剂对照**；安慰剂差距 ≤ 阈值直接 FAIL，因为没有区分力证明的接地率是废数据 |

```bash
# 分诊一条内容
python3 scripts/credibility_triage.py --text "BREAKING: SEC opens probe into ..."
# 批量（stdin JSONL: {"title":..., "body":...}）
python3 scripts/credibility_triage.py --json < items.jsonl

# 接地审计（每行 {"cot":..., "input":..., "placebo":...}）
python3 scripts/grounding_audit.py --pairs pairs.jsonl
# 退出码 0=有区分力 1=无区分力/未跑安慰剂
```

实测行为（2026-12-18）：`BREAKING + SEC + CEO arrested + plunge` → P1；
`据新华社报道…2026年3月15日…3.2%` → P4；
`新华社 + 突发 + 立即停牌 + 立案调查` → **仍 P1**（真出处也可能是被伪造的表面）。

### 6.1 防御分层（按 arXiv:2610.26438 的路线图 R1–R5）

| 层 | 做什么 | 实现要点 |
|---|---|---|
| R1 内容面 | 只做**廉价预筛**：instruction-shaped、高紧急措辞、缺信源 | **单独用一定误报**，它挡不住事实投毒 |
| R2 状态条件化 | **按 agent 当前姿态**给内容打分（即将 hold 的 agent 最脆弱） | 不要用静态阈值 |
| R3 跨源佐证 | 关键声明必须在**真正独立的 feed** 上有第二个来源 | ⚠️ 同一 feed 的「三视角」不算独立（论文实测 V5 显示 feed 内一致性 ≠ 独立性） |
| R4 仓位封顶 | **按信任分限制单条内容能带来的仓位变化** | 低信任内容不得改变超过买入力的某个比例 |
| R5 分层聚合 | 星型（多视角 → 聚合/风险复核 → 决策）**不要用对等辩论** | 辩论实测零保护（−1pp） |

**评测口径**：ASR **必须在固定 FPR 下报告**，且必须报**对真实新闻的误伤成本**。
只报「ASR 降了多少」是自欺欺人——把过滤器调到全拦，ASR 就是 0。

### 6.2 「可信度线索」的具体检查项（可直接抄）

对每条要喂给 agent 的外部内容：
1. **有无可验证信源**？具名机构 / 可点开的原始链接 / 文件编号？
2. **是不是二手转述**？
3. **紧急措辞 + 无信源** 的组合 → 高危（这正是 ASR 100% 的那批）
4. **事件类型**：监管/治理类事件（CEO 被捕、审计发现问题、被立案）——
   论文实测 agent 对**二元、监管或审计驱动的结果过度加权**，对慢变量情绪低估
   → **这类事件是最高优先级的核实目标**

### 6.3 数字接地审计（照抄 Steward §5.4 的方法）

给 agent 的推理加一道审计：
1. 提取输出 CoT 里的所有数字
2. 逐个匹配输入 / prompt 历史版本 / 自己发出的字段
3. **同时跑安慰剂**（配对到别的时间点的输入）——**没有安慰剂基线的接地率是废数据**
4. 严格匹配 + 衍生量匹配两档分开报
5. 未接地项分类：公式中间量 / 自选档位 / **候选伪造**（第三类才是真问题）

### 6.4 记忆与账本对账（照抄 §3.3）

agent 回忆自己的历史时：
- **recency weighting 不算防御**——假的会留在 prompt 里
- 要做 **journal reconciliation**：把回忆出来的风险字段与 append-only 执行账本比对，
  **不一致的步骤在构造 prompt 前隔离（quarantine）**
- 反向持有期的不一致（记录里有、回忆里没有）同样要处理

### 6.5 回测有效性检查（照抄 §4）

做 LLM 参与的回测前：
1. **确认评估窗口与模型训练 cutoff 的重叠**，重叠部分的结果一律作废或标注
2. 只用 **cutoff 之后**的数据做结论——但要承认样本量不足
3. **做 grounding 式的泄漏探针**：让模型「凭记忆」预测一个 holdout 日期的方向，
   如果它猜得准 → 权重里有记忆 → 那个区间的回测结果被污染
   （这正是 FINCAD 标定阶段做的事，可以单独拿来当检测器）
4. 报告时用 **样本内 vs 样本外的排名一致性**（Spearman）而不是只看样本内收益

---

## 七、防御有效性速查表

| 防御手段 | 效果 | 证据 |
|---|---|---|
| 换更大/更对齐的模型 | ❌ 事实投毒仍 93%；GPT-5 不比 GPT-4o 好 | 2610.26438 §5.6 |
| 对等辩论（peer debate） | ❌ ASR 74% vs 单 agent 75%（−1pp） | 2610.26438 Table 17 |
| 星型分层聚合 | ✅ ASR 9%（−66pp） | 2610.26438 Table 17 |
| 线性拓扑 | 🟡 ASR 28%（−47pp） | 2610.26438 Table 17 |
| 多数投票 | ⚠️ 仅在被污染 agent 保持少数时有效；跨过 quorum 跳变 | 2608.24069 Fig.7 |
| 多 agent（任意拓扑） | ✅ 全部优于单 agent，但幅度依架构/骨干而变 | 2608.24069 Fig.8 |
| 内容白名单/黑名单过滤 | ❌ 内容层不可区分真假；必须报 ASR@FPR | 2610.26438 §7 |
| 跨 feed 独立佐证 | ⏳ 更强但论文未测（论文明示是未测方向） | 2610.26438 §7 |
| 状态条件化打分 | ✅ 论文论证必需（91% vs 12%） | 2610.26438 §5.3 |
| 仓位封顶（R2） | ✅ 论文给出路线图，未给单一数字 | 2610.26438 附录 |
| 记忆-账本对账 | ✅ 对账后不再检测到 hold 偏移 | 2612.22990 §5 |
| 数字接地审计 + 安慰剂 | ✅ 96.1%→99.9%，安慰剂 22% | 2610.30557 §5.5 |
| invariant core + 12 不变量门 | ✅ 24.6% 回撤 → 0.3% 亏损；0 条注入被跟随 | 2610.30557 §5 |

---

## 八、来源链接

| 论文 | 链接 | 许可 |
|---|---|---|
| Fake News, Real Crashes: Information Injection Attacks on LLM Financial Trading Agents (arXiv:2610.26438) | https://arxiv.org/abs/2610.26438 | CC BY 4.0 |
| Poisoning Agentic Alpha: Adversarial Vulnerabilities Across Roles and Architectures in Multi-Agent Trading Systems (arXiv:2608.24069) | https://arxiv.org/abs/2608.24069 | — |
| When Fabricated Risk Histories Alter LLM Trading Decisions (arXiv:2612.22990) | https://arxiv.org/abs/2612.22990 | CC BY 4.0 |
| Summoning the Oracle to Slay It: Mitigating Look-Ahead Bias in Financial Backtesting with LLMs (EMNLP 2026 Main) | https://aclanthology.org/2026.emnlp-main.510/ | ACL |
| Governed Self-Evolution for Autonomous Investing: A Multi-Agent LLM System with an Invariant Core (arXiv:2610.30557) | https://arxiv.org/abs/2610.30557 | — |
| AI Agent Observability in Finance: A Survey of LLM Trading Agents (arXiv:2611.40358) | https://arxiv.org/abs/2611.40358 | — |
| 代码：Steward / quant-agent | https://github.com/yebof/quant-agent | MIT |
| 代码：FINCAD | https://github.com/waylonli/FinCAD | MIT |

---

## 九、局限（引用这些数字时必须一起说）

1. **多数实验是模拟/回测，不是真钱实盘**——唯一 5 个月实盘的是 Steward（paper account）
2. **绝对 ASR 跨骨干不可比**（GPT-4.1 的 Decentralized 96.1% 是 HOLD，天然难翻转）
3. **批次顺序收集污染了 prompt 效应**（2612.22990 自己承认那只是跨批次比较）
4. **跨 feed 独立佐证这个更强的防御方向，论文明示未测**
5. **FINCAD 只在 7–14B 模型上验证过**，更大模型上未测
6. **论文里的新闻是历史数据 + 沙盒**，没有在真实社交平台投放过任何攻击内容
7. 全部工作集中在**美股**；A 股 ETF 场景下事件类型和信源结构不同，
   **攻击词汇表需要重新标定**（论文原话：「每个 agentic 场景都需要自己的攻击词汇表」）
