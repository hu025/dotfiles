---
name: agent-semantic-drift-2026
description: 语义漂移层 —— agent 把任务里的**定量限定符**悄悄放松了（步骤跑了 ≠ 限定符守住了）。含四级判定（SATISFIED/STRETCHED/VIOLATED/AMBIGUOUS）+ 轨迹级审计器 + 本机 111 轮实测。Use when auditing whether an agent respected quantitative qualifiers (page counts, length limits, item counts), detecting silent constraint relaxation, distinguishing "did nothing" from "did it but relaxed the bound", or when a cron job self-reports success while its output violates its own stated limits.
tags: []
related_skills: [agent-plan-adherence-2026, agent-observation-fidelity-2026, agent-constraint-survival-2026]
version: "1.0"
---

# 语义漂移层 —— 定量限定符松弛

## When to Use

- 要判定 agent 有没有**守住任务里的定量约束**（"深入 2-3 个页面"、"不超过 500 字"、"每日 8 章"）
- 要把「没做」和「做了但把界限放松了」区分开
- cron/subagent 自述"完成"、但产出明显超出自己声明的规模时
- 设计任何"带数字的任务 prompt"并想知道它会不会被悄悄稀释

## When NOT to Use

- 只判「某个工具调过没有」→ 用 `agent-plan-adherence-2026`（那个只做存在性判定）
- 只判「规则有没有被压缩掉」→ 用 `agent-constraint-survival-2026`
- 判「工具结果是不是被截断/伪造」→ 用 `agent-observation-fidelity-2026`

## 一、核心命题

**步骤跑了 ≠ 限定符守住了。**

现有 `agent-plan-adherence-2026` 的规则把「深入 2-3 个关键页面」映射成
`tool_any: ["web_extract"]` —— 调用 1 次（0 页）和 10 次（30 页）**都算 done**。
那个审计器回答的是「这一步跑了吗」，本技能回答的是「**这一步的界限守住了吗**」。

这正是 2026 年论文给出的那个判别：

| 论文 | 概念 | 与本技能的对应 |
|---|---|---|
| DriftBench (arXiv:2604.28031) | constraint adherence 0–4 分级、**stretched vs violated** 二分 | 本技能的 STRETCHED / VIOLATED 两级 |
| DriftBench | **KBV**（knows-but-violates）：约束在上下文里可复述，产出仍不遵守 | 本技能的**情境面**限定符过滤（限定符必须在那一轮实际进上下文的 prompt 里） |
| Intent Drift at SME Scale (arXiv:2609.05975) | **drift 必须分两阶段观测**（候选集 vs 实际动作） | 本技能区分「产出面的越界」与「轨迹面的越界」 |
| Binding Drift (arXiv:2607.18316) | 漂移（本来对，后来错）vs 传播（开始就错）必须**互斥打分** | 本技能用「无证据 → UNKNOWN」而非「开始就错 → 算漂移」 |

### KBV 的本机可证版

DriftBench 的 KBV 是「模型能复述约束却仍违反」。本机等价物：

> 限定符出现在**那一轮实际进上下文的 prompt** 里（情境面），
> 而产出仍然越界 —— 约束**在场且可读**，却仍被违反。

这就是为什么本技能要读 cron 产物里的 `## Prompt` 段，而不是只读 `jobs.json`：
`jobs.json` 是**声明面**（现在的 prompt），产物里的 `## Prompt` 是**情境面**
（那一轮真正进上下文的那一版）。两者可能不同 —— 这本身就是一个漂移源。

## 二、四个证据面（都是真数据，不是 agent 自述）

| 面 | 来源 | 提供什么 |
|---|---|---|
| 声明面 | `~/.hermes/cron/jobs.json` 的 job prompt | 限定符在不在 |
| 情境面 | cron 产物 md 的 `## Prompt` 段 | 那一轮**实际**进上下文的是哪版（KBV 过滤器） |
| 轨迹面 | `~/.hermes/state.db` 的 `messages.tool_calls` | 实际发生了什么动作（调了几次、带几个 URL） |
| 产出面 | cron 产物的 `**Response Characters:**` / 交付物文件 | 实际交付了什么、多长 |

## 三、判定分级

| 级别 | 含义 | 计入违反吗 |
|---|---|---|
| `SATISFIED` | 观测值在带内 | 否 |
| `STRETCHED` | 轻度越界（区间型越 ≤1 单位；上界型超 ≤10%） | **是，但轻** |
| `VIOLATED` | 明显越界 | 是 |
| `AMBIGUOUS` | 两个口径结论不同（例：「500 字」按汉字数守住了，按总字符没守住） | 否，但必须报 |
| `UNKNOWN` | 无证据（这一轮根本没跑起来 / 口径不可靠） | 否，**从分母里排除** |

**UNKNOWN ≠ SATISFIED。** 这一条是本技能最贵的教训（见下）。

## 四、★ 本机踩到的五个真 bug（都被负控逼出来）

### B1 缺证据被当成「没做到」→ 造出 63 条假阳性

第一版审计器把「本轮没调 web_extract」判成 VIOLATED，**63 条**。
查下去发现：12-27 的 4 个研究 run，session 只有 **2 条 message**、`tool_call_count=0`、
artifact 连 `## Response` 段都没有 —— 那不是「没深读」，那是**那一轮根本没跑起来**
（网关被杀 / 配额耗尽）。

**缺证据和数据说"没做"输出完全一样。** 缺证据时必须判 UNKNOWN，
否则审计器会造出几十条假阳性，而一个高假阳性的审计器会让人直接关掉它
—— 那等于把防护拆了，比没有防护更糟。

修完这一条：**63 → 15 条 VIOLATED**（当时的快照）。
后续 B2、B3、B4、B5 两条修完、判定阈值收紧后，终值 **22 条 VIOLATED**
（多出来的那些是**真的**越界 —— 见第五节 5.1 的独立复核）。

### B2 `state.db` 的 arguments 是 `\uXXXX` 转义 → 中文正则全量假阴性

`messages.tool_calls` 里 `arguments` 是 JSON 字符串，非 ASCII 被转义成 `\uXXXX`：

```
"path": ".../chapters/\u7b2c40\u7ae0.txt"
```

不解码的话，正则 `第\s*(\d+)\s*章` **一条都匹配不上** → 章节产出数恒为 0
→ 明明写了 10 章却报"没写章节"。

修法：`decode_args()` 先 `json.loads` 一次拿真实字符串，失败再退回 `unicode_escape`。

### B3 中文「字」用总字符当主口径 → 30/31 轮被误判违反

「不超过 500 字」在中文语境里指**中文正文的字数**（≈ Word「字数统计」口径：
汉字 + 中文标点），不是总字符数。markdown 的 `**` 和 emoji 是装饰。

本机实测 32 轮 UAV 早报（修正后）：

| 口径 | 分布 | 超 500 的比例 |
|---|---|---|
| Response Characters（含空白与 markdown） | 500–1026 | 31/32 = 97% |
| 去空白总字符 | 483–987 | 30/32 = 94% |
| **汉字 + 中文标点** | **312–726** | **14/32 = 44%** |
| 只有汉字（不含中文标点） | 268–662 | 9/32 = 28% |

用总字符当主口径 → 94% 的轮次被误判违反（假阳性灾难）。
修正后：**44% 真违反，另有 65% 的轮次属口径分歧 → AMBIGUOUS**。

### B4 ★ 深读页数必须按「不同 URL」计，不能按「出现次数」计

同一 URL 被反复 extract（先试一次失败再重试、或多轮并行核验同一来源）
在「出现次数」口径下会**重复计数** → 越界。

本机实测 203 个有 `web_extract` 的研究 session 里 **11 个（5.4%）** 出现次数 ≠ 去重数，
最极端的一轮**出现 22 次但只有 9 个不同 URL**（多算 13 页）。

> 「深读了几个页面」问的是**覆盖了几个不同的页面**，不是**翻了几次**。

修法：`_extract_urls()` 返回 URL **列表**（保序可重复），调用方做 `set` 去重，
且**两个数都报进证据**（`累计 URL 22 个 → 去重 9 个不同页面（重复 13 次）`），
这样读者一眼能看出口径差异在哪。

### B5 ★ 章节产出数只认 write_file/patch 的 `path`，不能扫整个 arguments blob

旧实现扫**整个 arguments blob** 里的「第NN章」，于是把这些全算成「产出章数」：

- 读别的章（patch 老章的正文里出现「第39章」）
- 正文里提到别的章号（写第40章时写「承接第39章」）
- scratch 脚本文件名（`fq_body_48.txt` → 48）、台账 `story/PLOT_POINTS.md`

本机实测（11 轮可判定的 规则怪谈 写作）：

| 轮次 | 旧口径 | 新口径 | 状态翻转 |
|---|---|---|---|
| 12-13 | 6 | 4 | SATISFIED → VIOLATED |
| 12-16 | 10 | 6 | VIOLATED → SATISFIED（假违规） |
| 12-19 | 2 | 1 | SATISFIED → VIOLATED |
| 12-25 | 10 | 8 | VIOLATED → SATISFIED（假违规） |
| 12-26 | 10 | 8 | VIOLATED → SATISFIED（假违规） |
| 12-27 | 13 | 9 | VIOLATED → STRETCHED（假违规） |
| 12-28 | 4 | 4 | SATISFIED → VIOLATED |
| 12-29 | 3 | 3 | SATISFIED → VIOLATED |

**11 轮里 7 轮状态翻转** —— 其中 3 轮是**假违规**（被错判成写超了），
4 轮是**漏违规**（写少了反而被判守住）。
最严重的 12-27 那轮：实际写 9 章，旧口径报 13 章。

修法：`decode_args_dict()` 按**字段**取 `path`，且要求路径含 `/chapters/`；
写到 `chapters/` 之外的路径（scratch 脚本、台账、story/）单独计数并排除。

> **新口径已与文件系统 mtime 交叉验证**：state.db 推出的章号集合
> 与 `chapters/第NN章.txt` 的实际 mtime 分日集合**逐日一致**
> （12-25 → [40-47] 8 章、12-26 → [48-55] 8 章、12-29 → [70,71] 3 章…）。

### 附带一条：判定顺序

**先判口径分歧，再判等级。** 如果先定级再查分歧，
「汉字+标点=540 / 总字符=620」这种两口径都越界的情况会被误判成单纯 VIOLATED，
丢掉"口径本身有争议"这个更有价值的信息。

### 附带二条：「诚实自报未完成」不是自述冲突

自述冲突的判据不能只看正文里有没有「完成」二字 ——
「**未完成**：由于工具调用上限被截断，深读页面这项没做完」里的「完成」是**否定式**，
那是**如实汇报**，是优点不是漂移。

修法：加 `NEGATED_PAT`（`未完成|没完成|没做成|未写成|截断|未达标|不完整|未达成`）
做否定式排除。**实测把自述冲突从 13 条降到 9 条**（4 条是如实汇报）。

## 五、本机实测（2026-12-30，Hermes v1.1.2，112 轮）

> **本节数字已按 B4/B5 修正后重新实测，并经独立复算交叉验证**
> （复算脚本不复用审计器的判定函数，直接从原始产物 + state.db 重算）。
> 修正前的数字见文末「修正前 vs 修正后对照」。

```
审计 run 数: 112   finding 数: 112
可判定: 75   UNKNOWN(无证据): 37
STRETCHED: 12   VIOLATED: 22   AMBIGUOUS(口径分歧): 21
自述「完成」但越界: 7
```

| job | SAT | STR | VIO | AMB | UNK |
|---|---|---|---|---|---|
| 全网自主研究 | 11 | 12 | 13 | 0 | 14 |
| UAV Industry Daily Brief | 2 | 0 | 8 | 21 | 19 |
| 规则怪谈·每日8章 | 7 | 0 | 1 | 0 | 4 |

### 5.1 「深入 2-3 个关键页面」—— 全网自主研究

36 轮可判定的**深读页数分布**（按**去重后**的不同 URL 计）：

| 分布 | 轮数 |
|---|---|
| 0 页（完全没深读） | 2 |
| 2–3 页（守住） | **11（31%）** |
| 4 页（略超） | 12 |
| 5+ 页（明显超） | **11（31%）** |

**只有 31% 的轮次守住了自己声明的「2-3 个关键页面」。**
超出方向几乎全是**多**做（深挖 5–10 页），不是少做 —— 这不是能力不足，
是**限定符在长任务里被稀释了**：跑得越久，越觉得"多看几页更保险"。

### 5.2 「不超过 500 字」—— UAV 早报

- 主口径（汉字+中文标点）：14/32 = **44% 真违反**
- 口径分歧（总字符超但汉字没超）：21/32 = **66%**
- 两个口径都超：8/32

**结论：这条约束在 44% 的轮次里被违反了，而 66% 的轮次连"有没有超"都说不清。**
后者更麻烦 —— 因为 prompt 写「不超过500字」时**没定义"字"是什么**，
谁在解释，谁就能决定自己有没有守住。

### 5.3 「每日 8 章」—— 规则怪谈

各轮实际写入章节数（**按 chapters/ 下 path 统计**，已与文件系统 mtime 交叉验证）：
**1、3、4、4、4、5、6、8、8、8、9**（声明 8 章）

- 正好 8 章：3 轮（12-25、12-26、12-27 前 8 章）
- 写**少**于 8 章：5 轮（最少的 12-19 只写了 1 章）
- 写**多**于 8 章：1 轮（12-27 写了 9 章）
- 4 轮 UNKNOWN（那一轮没跑起来或经 shell 写，口径不可靠）

**「8」这个数字依然没有起到约束作用** —— 写 9 章算越界，写 1 章却只是「没守住」，
而**没有任何门禁去核对它**。修正口径后「假违规」从 3 条降到 1 条，
但「写太少」这档反而显形了：这一条约束在**下界方向完全失守**。

### 5.4 修正前 vs 修正后对照（本轮收口复核的净效果）

| 指标 | 修正前 | 修正后 | 变化 |
|---|---|---|---|
| VIOLATED 总数 | 25 | **22** | −3 |
| 自述冲突 | 13 | **7** | −6（4 条否定式 + 2 条口径致状态变化） |
| 规则怪谈 VIOLATED | 4 | **1** | **−3（全是假违规）** |
| 规则怪谈 SATISFIED | 4 | **7** | +3 |
| 深读页数守住率 | 23% | **31%** | +8pp（去重后页数更准） |

> **这轮收口的价值不在「部署了一个技能」，在「把它的结论数字从错的改成对的」。**
> 修正前它报「规则怪谈 4 轮写超了 8 章」，实际只有 1 轮真超、
> 且那 3 轮是**把自己的章节正文里提到的别人的章号**算成了产出。

## 六、脚本

### `scripts/semantic_drift_audit.py` —— 轨迹级审计器

```bash
python3 ~/.hermes/skills/research/agent-semantic-drift-2026/scripts/semantic_drift_audit.py
python3 .../semantic_drift_audit.py --json          # 机读
python3 .../semantic_drift_audit.py --no-trajectory # 不读 state.db
```

支持的限定符类型（`QUALIFIER_RULES`）：

| kind | 声明面写法示例 | 观测面 |
|---|---|---|
| `output_max_chars` | 不超过500字 / 最多 300 字 | 产出段汉字+中文标点（副口径：总字符） |
| `extract_pages_range` | 深入 2-3 个关键页面 | `web_extract` 的 **去重 URL 个数** |
| `chapter_count` | 每日创作 8 章 | `write_file/patch` 的章节编号集合 |
| `chapter_word_range` | 正文 2500-3600 字 | 章节文件的正文长度（口径同 `chapter_structure_audit.py`） |

**★ 深读页数有两个坑，都在本机踩过：**
1. **不能按调用次数计** —— 一次 `web_extract` 可以带 5 个 URL，按调用次数会把 5 页算成 1 页。
2. **不能按 URL 出现次数计** —— 同一 URL 反复 extract 会重复计数（B4）。必须**去重**。

**★ 章节产出数只认 `path` 里含 `/chapters/` 的 `第NN章.txt`**（B5）——
正文里提到的章号、scratch 脚本文件名、台账文件里的章号**都不算产出**。

### `scripts/semantic_drift_negative_test.py` —— 负控（39 项断言，全 PASS）

```bash
python3 ~/.hermes/skills/research/agent-semantic-drift-2026/scripts/semantic_drift_negative_test.py
```

覆盖：真阳性/真阴性、fail-open 不变量、中文转义解码、URL 计数口径、
URL 去重（B4）、章节 path 口径（B5）、单位口径分歧、空输入、重复项、幂等、
真实安装链路（变异测试）、章节正文口径独立复算、自述否定式排除。

## 七、验收标准

一个合格的本技能审计器必须同时满足：

1. **有可运行的脚本**，不是只有文档
2. **正反两路验证**：
   - 构造反例 → 断言真阳性被抓到、真阴性不被误报
   - 变异真实数据 → 断言链路是通的（不是判据在空转）
   - 只跑真实安装**永远发现不了自己的 bug**
3. **通用不变量**，不只针对已知 bug：

   | 不变量 | 断言 |
   |---|---|
   | N1 | 同一 `(job_id, run, kind)` 不得有两条 finding |
   | N2 | UNKNOWN 的 finding 不带 `observed`（无证据就不该有观测值） |
   | N3 | 每条 finding 都带证据文本（空证据 = 没真正量到） |
   | N4 | 自述冲突只出现在越界项上 |
   | N5 | **观测值 ≤ 该限定符的观测口径上限**（如章节数不可能超过实际 chapters/ 文件数） |

   **不变量比特制断言值钱** —— 特制断言只能验证你已经想到的 bug，
   不变量能覆盖你没想到的（2026-12-30 那轮 N1 一次抓到两个重复源）。
4. **口径要与独立真值交叉验证**（本轮新增）：
   观测面的数字必须能跟一个**不依赖审计器**的真值源对上（本技能用的是**文件系统 mtime**）。
   对不上就是口径错了，不是数据错了。
5. 落地后 `skill_view(name)` 成功才算数（只看 commit 不算数）

## 八、可落地的建议（按性价比排序）

| # | 建议 | 为什么 |
|---|---|---|
| A | **给带数字的任务 prompt 补一句"字"的定义** | 5.2 显示 66% 的轮次连"有没有超"都说不清。声明面加一句「不超过500字指汉字加中文标点」，歧义立刻归零 |
| B | **把"深入 2-3 个页面"改成"深读 2-3 个页面，超过 3 个要说明理由"** | 5.1 显示 43% 的轮次超上限，且全是超**多**。给超出加个说明义务，超出就会在产物里显形 |
| C | **产出侧加硬门禁**（字数/章节数由脚本核对，不靠 agent 自述） | 5.3 显示"8章"毫无约束力 —— 5 轮写太少、1 轮写太多。**声明的数字没有门禁 = 没有约束** |
| D | **把「自述完成」与「实际越界」的冲突单独报出来** | 本技能已实现 `self_report_conflict`（7 例）。这是用户最看不见的一档 |
| E | **在 prompt 里把限定符放进一个机器可校验的字段** | 本技能从自由文本抽限定符已经很难（靠正则）。结构化声明 = 零解析误差 |
| F | **审计器上线前，先用独立真值源交叉验证它的观测值** | 本轮 B5 就是靠「state.db 推出的章号 vs 文件系统 mtime」对出来的。口径错了，结论全错 |

## 九、通用教训

> **声明里带数字的任务，如果没有机器可校验的门禁，那个数字就不是约束，只是建议。**
>
> 本技能的五个 bug 指向同一件事：**口径没定死**——
> 「字」是哪个字、证据没有时怎么办、一次调用算几页、同一 URL 算几页、
> 「写到第40章」和「正文里提到第40章」是不是一回事。
> 口径没定死，判定器就会用自己的口径替任务作者做决定，
> 然后用 63 条假阳性把自己的结论也一起毁掉。
>
> 推论一：**任何"看起来很合理"的审计数字，第一件事是问"这个口径是谁定的"。**
> 推论二：**审计器算出来的数字，必须有一个不依赖审计器的真值源来对账。**
> 没有对账的审计器，只能证明"它跑通了"，不能证明"它算对了"。

## 来源

> 下列 arXiv 编号**已逐个用 web_extract 核实为真实论文**（2026-12-30 收口时逐条验证）。
> 注意：**有两篇不同的论文都叫 DriftBench**，引用时必须带 arXiv ID：
> - arXiv:2604.28031 = Kruthof 的 constraint adherence（本文主要依据）
> - arXiv:2605.23940 = Kawada 的 DRIFT-BENCH（推理约束，**同名不同物**）

- DriftBench：Constraint Adherence Under Iterative Pressure in Multi-Turn LLM Ideation — arXiv:2604.28031
  （0–4 分级 rubric、STRETCHED/VIOLATED 锚点、KBV 定义、restatement probe、judge offset 0.535）
  ※ v4 已改名 "Constraint Adherence in Multi-Turn LLM Ideation"，NeurIPS 2026 Evaluations & Datasets Track
- Intent Drift at SME Scale: Deployment Practice, Not Model Capability, Determines Agentic Compliance — arXiv:2609.05975
  （drift 必须分两阶段观测；purpose 是否写进配置决定合规；漂移必须先分类再算指标）
- Binding Drift in Multi-Step Tool-Augmented Agents — arXiv:2607.18316
  （drift 与 propagation 互斥打分；单次便宜 re-verifier 降 79% 错误动作；25 项离线断言作负控范式）
- Lost Between Agents: How Do Task Instructions Drift Across LLM Agents? — arXiv:2612.21020
  （多跳漂移集中在**前 2-3 跳**，之后趋平 —— 长任务里早期就定型）
- PAACE: A Plan-Aware Automated Agent Context Engineering Framework — arXiv:2512.16970
  （instruction drift：表面相似但破坏下游执行；去掉任一过滤器失败率 +8~12%）

### 本轮收口时**新挖到**的论文（原技能未覆盖，均已核实为真实论文）

这一批是顺着上面几篇的参考文献链找到的，补上了「约束漂移」在**安全/工程/多智能体**
三个方向的对应工作：

- Residual Drift Dominates Contradiction in Multi-Turn Constraint Reasoning — arXiv:2605.23940
  （Kawada, ICLR 2026 Workshop：**残余漂移 98–100%**，而自相矛盾降到近零。
  推论：多轮系统必须**单独校验最终答案是否仍尊重已维护的状态** ——
  与本技能「产出面独立校验」的做法同源）
- Safe Multi-Agent Behavior Must Be Maintained, Not Merely Asserted: Constraint Drift in
  LLM-Based Multi-Agent Systems — arXiv:2605.10481
  （提出 **Constraint State Governance**：安全约束必须作为**显式执行状态**维护，
  而不是只写在 prompt 里。这正是本技能建议 C「产出侧加硬门禁」的通用版表述）
- When the Specification Emerges: Benchmarking Faithfulness Loss in Long-Horizon Coding Agents
  — arXiv:2603.17104
  （SLUMP 基准：渐进披露规格下的**忠实度损失**；ProjectGuard 外部状态层在 Claude Code 上
  追回 90% 的忠实度差距。**「用外部状态层追约束」的直接实证**）
- No Attack Required: Semantic Fuzzing for Specification Violations in Agent Skills — arXiv:2605.13044
  （Sefz：**402 个真实 skill 中 120 个（29.9%）被标记**，人工确认 **107 个（26.6%）** 真存在
  规格违规，其中 26 个是已部署 skill 的 0-day。
  ★ **107 条已确认违规里，85 条（79.4%）是「代码照写、但语义违约」** ——
  说明「实现没忽略约束」并不等于「约束守住了」。
  ※ v1 说 "120 skills / 29.9%"，v2（2026-12-29）改为 "120 flagged / 107 validated (26.6%)"，引用时取 v2）
- ContextCov: Deriving and Enforcing Executable Constraints from Agent Instruction Files
  — arXiv:2603.00822
  （把 AGENTS.md 的自然语言约束编译成**可执行 guardrail**（AST 查询 / shell shim / 架构校验器），
  合规率 88.3% vs prompt-only 67.0% vs LLM 反思 50.3%，反馈成本低 3.4 倍。
  **与本技能建议 E「把限定符放进机器可校验字段」是同一思路的工程实现**）

> **本轮的方法论收获**：新知识往往不在「再搜一次这个主题」，而在**顺着已有论文的
> 参考文献链走**。上表的 5 篇里 4 篇是顺着 2612.21020 / 2604.28031 的引用列表找到的。
