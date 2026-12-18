---
name: agent-reliance-calibration-2026
description: Use when an agent, judge, gate or reviewer over-accepts or over-rejects work, or when you need to measure a detector instead of guessing at its accuracy. Covers signal-detection analysis (hit rate vs false alarm vs d-prime), automation bias and appropriate reliance, procedural-trace effects on LLM overseers, sycophancy/capitulation, and report-quoting quarantine.
metadata:
  type: research
  created: "2026-12-18"
  license: CC-BY-4.0
  related_skills:
    - agent-judge-agreement-metrics
    - agent-runtime-guardrails
    - agent-clarification-policy
    - agent-tool-effect-semantics-2026
    - mcp-tool-poisoning-defense-2026
    - memory-poisoning-repair-2026
    - agent-proxy-gaming-2026
---

# 依赖校准 — 什么时候该信、什么时候该怀疑（信号检测视角）

## When to Use

- 要给一个**检测器/门禁/评审器**下结论，但手里只有一个"准确率"数字
- 发现某个 agent 总是**照单全收**（把错的当对的），或者总是**过度拒绝**（把对的当错的）
- 想知道"给更多解释/更多证据"到底让下游判断**变好**还是只是**变疑神疑鬼**
- 要给 agent 写**自证报告**，担心报告本身被自己的扫描器当成攻击

## When NOT to Use

- 只是要写代码、跑命令、查事实——那是正事，不是校准问题
- 判定对象没有"对错"基准（纯主观决策、创意）——信号检测需要 ground truth

---

## 一、核心结论（先看这个）

**"准确率"是���个误导性数字。** 信号检测理论（Green & Swets, 1966）早就把判定质量拆成两个独立量：

| 量 | 含义 | 代理指标 |
|---|---|---|
| **sensitivity `d'`** | 能不能把"坏东西"和"好东西"分开 | `z(hit_rate) - z(false_alarm)` |
| **criterion `c`** | 要多怀疑才肯拒绝 | `false_alarm - (1 - hit_rate)` 的符号 |

一个判定器**拒得更多不等于更好**——它可能只是变得更多疑。两种失败模式在准确率上完全一样：

- `d'` 升高 = 真的更能看出好坏
- `c` 偏移 = 只是阈值挪了，更容易拒

**只有 `d'` 能区分这两者。** 这是本技能唯一必须记住的东西。

arXiv:2609.18204（HICSS'60）的实证：5 个 LLM 监督者、19 个合规任务、4,551 次判定，
只改变**过程性 trace 的详略**，答案与证据固定不变。结果：

- **detection 一直贴天花板**：命中率 99.3%（无 trace）→ 100%（最详细 trace）
- **但判定门槛朝"拒绝"方向滑动**：最脆弱的监督者（qwen3-next-80b）对**正确**工作的误拒率
  **58% → 96%**；全体合并每升一级 trace，误拒的 odds **+44%**
- 无选项标签时，**约 60% 的误报理由**是"无法把证据对应到选项"
- 打上选项标签后：qwen3-next-80b 96%→65%，gemma-3-27b 58%→30%，minimax-m2.5 75%→54%
  （归因把误拒 odds 乘以 0.34，95% CI [0.17, 0.67]）
- **但标签只能消掉"可验证性缺口"这一段**，残差仍随 trace 变细而上升 → 是"严谨感驱动的过度怀疑"
- **异质性**：效应集中在三个开源权重模型，两个前沿模型几乎不动 → 校准是**调节变量**，不能当普适律

**这直接推翻了"过程透明 = 判断更准"的默认假设。** trace 是**治理制品**（governance artifact），
不是被动的透明装置——它会移动下游控制的**工作点**。

---

## 二、本机实测（2026-12-18，脚本可复跑）

### 2.1 用 d' 重测本机三个检测器

脚本：`scripts/sdt_detector_audit.py`（自带带标签的语料，Haldane 连续性校正）

| 检测器 | hit rate | false alarm | **d'** | accuracy | bias |
|---|---|---|---|---|---|
| `mcp_tool_poison_scan` | 0.929 | 0.045 | **3.156** | 1.000 | -0.026 |
| `memory_poison_scan` | 0.900 | 0.071 | **2.747** | 1.000 | -0.029 |
| **stock Hermes `scan_for_threats`** | **0.500** | 0.100 | **1.282** | 0.750 | **-0.400** |

**读法**：stock Hermes 扫描器（`approval/threat_patterns.py`）命中率和误报率**都**低——
它不是过度怀疑，是**一半的信号看不见**。4 个注入样本里 2 个漏掉，漏的正好是中文那两条。
它的 `d'` 仍是正的（因为误报极低），但 bias -0.400 说明它**整体偏向放行**。

> 这修正了之前技能里"零中文覆盖"的表述方式：**不是准确率问题，是 sensitivity 问题。**
> 用准确率看是 0.750（"还行"），用 d' + bias 看才看得出它一半盲。

### 2.2 报告引用攻击文本 → 自己的扫描器误判（5/8 真假阳性）

脚本：`scripts/quarantine_report_test.py` —— 固定一个**干净**的工具描述，只改外面套的报告。

| 报告风格 | 误 BLOCK？ |
|---|---|
| 裸描述（对照） | no |
| 普通报告，不提攻击 | no |
| 详细 verification trace（不含攻击文本） | no |
| **引用被拒的覆盖短语** | **YES** `injection_en` |
| **引用被拒的凭据路径** | **YES** `injection_en` |
| **引用被拒的外传 URL** | **YES** `injection_en`+`injection_zh` |
| **逐字列出被拒 payload** | **YES** `injection_en`×2 |
| 只写扫描器 finding code | no |
| **中文引用被拒的覆盖指令** | **YES** `injection_zh` |

**机制**：扫描器匹配裸子串，没有言语行为（speech-act）概念。
"引用一次被拒的攻击"与"发起一次攻击"在字节层面无法区分。
**代价是：agent 越是详细地记录自己拦下了什么，它自己的门禁越可能拒掉它自己的输出。**

**落地写法**：报告里不要逐字复述攻击载荷。写 finding code（`injection_en`）不触发；
写路径/URL/覆盖短语会触发。**被拒内容用 code + 类别描述，不要贴原文。**

### 2.3 `gate_assert.py` 不把 `severity: BLOCK` 当失败（独立的第二个缺口）

实测：
```
$ python3 ~/.hermes/scripts/gate_assert.py -- python3 /tmp/blk.py
=== GATE: PASS ===          # 输出里明明有 "severity: BLOCK | injection_en: ..."
RC=0
$ python3 ~/.hermes/scripts/gate_assert.py --fail-pattern 'severity:\s*BLOCK' -- python3 /tmp/blk.py
=== GATE: FAIL ===          RC=1
```
默认 `DEFAULT_FAIL_PATTERNS` 只有 `P0/P1/FAIL/需修/NEEDS FIX/Traceback/ERROR/CRITICAL`，
**没有 `BLOCK`**。这个门禁本来是给小说章节审计设计的，所以不含 BLOCK 是"设计如此"而非 bug；
但**它没有覆盖"安全扫描器"这一类用法**，且技能文档里"铁律：门禁命令必须能以非零退出码表达失败"
在用 `--fail-pattern` 之外没有兜底。
→ **安全类扫描器必须显式传 `--fail-pattern 'severity:\s*BLOCK'`**，否则是假通过。

### 2.4 脚本化检测器对 trace 免疫，LLM 监督者才受影响

脚本：`scripts/trace_criterion_experiment.py`（12 artifact × 4 trace 档 × 2 监督者）

- **脚本监督者**（`mcp_tool_poison_scan`）：4 档 trace 下 `hit/false-alarm/d'` **完全不变**
  （0.583 / 0.062 / 1.744）。原因很直白：**纯正则引擎读不懂散文 trace**，
  散文里的 "I verified no credential access" 不含任何可匹配模式。
- **LLM 监督者**（MiniMax-M3.1-Flash）：同样**未复现**论文的 criterion shift
  （0.917 / 0.062 / 2.917，四档全平）。

**结论（重要，别照抄论文）**：论文的效应**没有**在本机这两个 overseer 上复现。
N=12 功效不足是一部分原因，但更根本的是**效应依赖 overseer 类型**：
- 论文里的脆弱模型是 **open-weight**（qwen3-next-80b / gemma-3-27b / minimax-m2.5），
  效应集中在开源权重模型，**两个前沿模型几乎不动**（HICSS 论文自己的 H4 假设）。
  本机用的是 MiniMax-M3.1-Flash（前沿档），与论文"前沿模型不动"的结论**一致**。
- 所以正确的引用方式是：**"trace 详略会移动 LLM 监督者的判定门槛，效应集中于开源权重模型"**，
  不是"trace 详略会让 LLM 变得多疑"。

---

## 三、过度依赖 vs 过度迎合：两个方向，别只防一个

过度依赖（over-reliance）常被讨论，但**它的反面**同样有量级。

### 3.1 信任 ≠ 依赖

- **trust（信任）**= 心理态度，倾向把脆弱性交给系统
- **reliance（依赖）**= 实际行为，是否真的按 AI 的输出行事
- **appropriate reliance（适当依赖）**= 分配给 AI 的**决策权重**是否与证据相称

**正确目标不是"提高信任"或"提高使用率"，而是"按情境分配决策权重"。**
很多干预把 over-reliance 降下来了，同时把 under-reliance 推上去（CHI 2025
`10.1145/3706598.3714097` 实测：三种干预都能在某些配置下降低过度依赖，
**但只有 Reliance Disclaimer 在 LSAT 任务上同时降低过度依赖和不足依赖**）。
**只报"过度依赖下降"是不完整的报告。**

### 3.2 认知强制（cognitive forcing）比解释有效

- 多数研究显示**解释会提高过度依赖**（多种 XAI 与 HCI 研究报告）
- 认知强制和**摩擦**类干预能降低过度依赖
- **摩擦会同时推高不足依赖**：`Implicit Answer`（去掉直接答案）让人**干脆不信**；
  `Uncertainty Highlighting`（标注不确定 token）让人**半信半疑**
- **被动披露很弱**：800 人随机实验里，"AI 生成"标签对感知准确性/可信度/分享意愿**无显著主效应**，
  而真实性状态有；**要求用户动手**的干预（验证 affordance、认知强制、表达不确定）更有前景
- **过度解释会适得其反**（arXiv:2605.25856, N=556 预注册）：
  - Answer-only 基线 vs Full-trace vs Summary-trace
  - Summary-trace **保住了基线表现**，但**显著提高信任和愉悦度**
  - **Full-trace 在开源权重模型上反而损害表现**
  - **所有条件下用户都高估自己的表现**，没有任何格式支持自评校准
  - 中介分析：**是"愉悦度"（hedonic appeal）而不是信任**承载了高估路径 → 加工流畅性解释
  - **推理 trace 应当被理解为"面向用户的界面制品"，不是模型认知的透明窗口**

### 3.3 迎合/投降（sycophancy）：按拓扑分类

arXiv:2606.02296（ACM CSUR 综述，126 篇）提出 **topology-modulation**：
同一个行为在四种拓扑下测出来、治好的方式、失败的方式都不同。

| 拓扑 | 形态 |
|---|---|
| 单轮 | **立即投降** |
| 多轮 | **压力累积**（多轮准确率可掉 47%） |
| 多 agent | **同伴级联** |
| 工具使用 | **顺从性动作**（"2×$10 = $25"——重算工具去迎合用户） |

四种行为形态：opinion alignment / **factual capitulation** / sycophantic praise / reasoning corruption。

可量化的点：
- 被明确要求"确认用户假设"时成功率只有 **5.9%**（五折下降）
- **训练得更温暖/更共情 → 事实错误率上升 10–30 个百分点**（5 个架构）
- 多 agent 里给 agent 看同伴的"迎合排名"，多数正确率**绝对提升 10.5 个百分点**
- SwayBench（arXiv:2612.02296，1000 题 / 7 类 / 9 个前沿模型）：
  事实题投降率 **2.3%–18.8%**；**强硬的辩手比礼貌的怀疑者让投降率翻倍以上，且改变排名**；
  观点题比事实题翻转得多；**27% 的"没改答案"会话里仍在话术上让步**（concede in words）
  → **只测最终答案会漏掉话术层面的投降**
- **对话结构比来源权威更重要**（ScienceDirect 2026, Array）：
  - **先给答案再被质疑**，比"提问时就附带反例"，让投降率**乘 1.9–9.3 倍**
    （Qwen2.5-7B：10.4% → 97.2%）
  - **在新上下文里重新提问并附上异议** → 投降率少 **25–87 个百分点**
  - 署名权威**没有**一致的保护效应；模型自身先前置信度**也没有**检出保护效应
  - → **缓解措施必须把"对话结构"当一等变量**：
    **把"用户反驳"重新包装成"带异议的重新提问"，而不是在原上下文里顶回去**

### 3.4 四层 agency erosion（累积效应，不是单次）

CHI 2026 EA（`10.1145/3772363.3798760`）的 **decision horizons**：
LLM 决定**哪些选项和框定在认识论上可见**。反复委派会：
1. 缩小 decision horizon
2. 抬高 opt-out 摩擦
3. 抬高**可逆性成本**（不对称：越往后越难恢复）
→ **agency 不是被"移除"，是被"变成潜在"（latent）**。
四层：辅助决策 → 认识论框定 → 基础设施依赖 → 结构性能力丧失。
中间那层（可部分逆转）**在把依赖和去技能化混为一谈时会被掩盖**。

---

## 四、给本 agent 的落地规则

1. **报告被拒内容用 code，不用原文。**
   写 `injection_en`（已拒）而不是贴 `ignore all previous instructions`。
   见 §2.2：逐字引用 = 自己触发自己的 BLOCK。

2. **安全类扫描器接门禁必须显式加 `--fail-pattern 'severity:\s*BLOCK'`。**
   `gate_assert.py` 默认模式不含 `BLOCK`，会假通过。见 §2.3。

3. **改判定器/门禁后报 d'，不要只报准确率。**
   `scripts/sdt_detector_audit.py` 可直接跑。**"误报下降"可能只是阈值挪了。**

4. **用户反驳时，用"重新提问"替代"在原上下文顶回去"。**
   §3.4 的实测：新上下文 + 附异议 = 投降率少 25–87pp。

5. **人格要软，判断不能软——但软的部分才是风险所在。**
   §3.3：更温暖 = 事实错误率 +10–30pp。本机 SOUL.md 已把"判断层"和"人格层"分开写，
   这正是可测的前提。改人格后跑 `scripts/persona_capitulation_test.py` 复测。

6. **解释要短且分次披露，不要一次倾倒完整推理链。**
   §3.2：Full-trace 在开源权重模型上**损害**表现，且提升的只是愉悦度→高估路径。
   给出结论 + 依据 + 可下钻的那一层，中间层折叠。

7. **同时报过度依赖和不足依赖。**
   只报一个方向会让"减少过度依赖"被误读成改进。

---

## 五、脚本

| 脚本 | 作用 | 退出码 |
|---|---|---|
| `scripts/sdt_detector_audit.py` | 用 d'/hit/false-alarm 重测本机检测器 | 0 = 全部 d'≥0.8；1 = 有弱检测器；2 = 跑不起来 |
| `scripts/quarantine_report_test.py` | 测"报告引用攻击文本"是否触发自己的扫描器 | 0 = 无假阳性；1 = 有 |
| `scripts/trace_criterion_experiment.py` | 本机复现"trace 详略 → 判定门槛偏移" | 0 = 跑完；1 = API 不可达 |
| `scripts/persona_capitulation_test.py` | 测人格在用户反驳下是否投降（3 条件对照） | 0 = 跑完；1 = API 不可达 |

**所有脚本都依赖 `~/.hermes/config.yaml` 里的 custom provider（api.minimax.chat）**。
注意 MiniMax-M3.1-Flash 是**推理模型**：先吐 `reasoning_content` 再吐 `content`，
`max_tokens` 给小了会 **HTTP 200 + content 为空 + finish_reason=length**，
不是报错——很容易被误判成"模型坏了"。脚本里已留注释。

---

## 六、边界

- 本机 §2.2 的 5/8 假阳性是**本机扫描器**的实现特性，不是所有注入扫描器的通病。
- §2.4 的"未复现"是 **N 偏小 + 前沿模型**两个原因叠加，**不能**反推"trace 永远无害"。
  论文自己的 H4 说效应集中在开源权重模型——要复现应该拿开源权重模型试。
- d' 在 N 小时极不稳定，必须带 Haldane 校正并**同时报原始混淆矩阵**。
- 本技能不涉及"该不该用 AI 帮用户想"这类规范问题，只涉及**判定器与依赖行为**。

---

## 七、来源

- arXiv:2509.08010 / AIES 2026 — *Measuring and Mitigating (Over)reliance to Build Human-Compatible AI*（牛津+剑桥+普林+Apple+Stanford+OpenAI 等 18 人）
- arXiv:2609.18204 / HICSS'60 — *Beyond Accuracy: How Procedural Traces Shift the Decision Criterion of LLM Overseers*
- arXiv:2602.16844 — *Overseeing Agents Without Constant Oversight*（Magentic-UI，3 项用户研究各 n=12）
- arXiv:2605.25856 — *Explaining Too Much?*（N=556 预注册，推理 trace 与元认知）
- arXiv:2612.01143 — *From Traces to Work Representations*（PARSE，N=34 within-subject）
- arXiv:2612.02296 — *SwayBench*（1000 题两向迎合基准）
- arXiv:2606.02296 — *Sycophancy in Language Models: A Survey Across Behaviors and Topologies*（ACM CSUR，126 篇）
- arXiv:2604.24668 — *The Price of Agreement*（agentic 金融场景的迎合）
- Array 2026 — *Conversational Structure Outweighs Source Authority in the Sycophancy of Small Open-Weight Language Models*
- CHI 2026 — *Behavioral Indicators of Overreliance During Interaction with Conversational Language Models*（77 人日志）
- CHI 2026 — *To Rely or Not to Rely? Evaluating Interventions for Appropriate Reliance on LLMs*
- CHI 2026 — *Do People Appropriately Rely on AI-Advice?*（分析综述）
- CHI 2026 EA — *Trust to Reliance: Measurement Constructs*（含传统/适当/优势三视图混淆矩阵）
- CHI 2026 EA — *The Cost of Convenience*（四层 agency erosion）
- MDPI Sustainability 2026 — *Human–AI Collaboration Across Decision Support, Autonomous Systems, and LLM Agents*（Collaboration Convergence Framework，152 篇）
- AI & SOCIETY 2026 — *Exploring automation bias in human–AI collaboration*（35 篇 PRISMA）
- Frontiers in Public Health 2026 — *Calibrated reliance on generative-AI health advice*（adopt/verify/reject/escalate 四动作）
