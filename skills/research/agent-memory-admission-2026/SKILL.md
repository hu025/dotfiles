---
name: agent-memory-admission-2026
description: "记忆写入准入层 — 什么值得被写进长期记忆。触发词：记忆准入、写记忆门禁、admission control、memory write gate、写不写、记忆污染、memory contamination、记忆超限、memory over budget、记忆取舍、写记忆该写什么、什么该记、记下来没、记忆膨胀、supersession、写入判据。"
version: "1.0"
author: Luna
license: MIT
metadata:
  hermes:
    tags: [agent-memory, admission-control, write-gate, contamination, supersession, hermes-self-improvement]
    related_skills: [agent-memory-supersession-2026, memsyco-memory-calibration, agent-retention-economics-2026,
                     agent-context-compression-policy, memory-progressive-disclosure, agent-memory-hierarchical-2026]
category: research
---

# 记忆写入准入层（Memory Write Admission）

## When to Use

- 要决定「**这条信息该不该写进长期记忆**」时（而不是「怎么存」「怎么取」）
- 记忆库膨胀、每次写入都要先删旧的才能塞进去时
- 记忆里出现「**旧事实还活着**」（更正写在同一条里，旧值没死）
- 怀疑记忆被**污染**（存进去的东西后来证明是错的/过时的）
- 要给 Hermes 的 memory 工具加**写入门禁**时
- 要区分「**容量上限**」和「**准入策略**」时

**不适用**：
- 冲突事实该信哪个 → `agent-memory-supersession-2026`
- 召回回来的记忆该不该影响答案 → `memsyco-memory-calibration`
- 上下文塞不下要压缩 → `agent-context-compression-policy`
- 证据留存/回收经济学 → `agent-retention-economics-2026`
- 记忆库分层与检索 → `memory-progressive-disclosure`

---

## 一、核心论点：容量上限不是准入策略

2026 年 agent memory 领域最重要的术语变化：**writing 有了自己的名字 —— admission control**（借自网络领域）。

绝大多数 agent 的「记忆管理」其实只做了两件事：

1. **容量上限**（memory 满了就拒绝写入 / 报错要求先删）
2. **检索时过滤**（召回不相关的就丢掉）

这两件**都不是准入**。准入会回答一个完全不同的问题：
> **这条内容在写进去的那一刻，是否有资格影响未来所有会话的行为？**

本机实测（本技能脚本，2027-01-02）：

| 指标 | 值 |
|---|---|
| MEMORY.md 当前用量 | **17,800 / 18,000 chars（98.9%）** |
| USER.md 当前用量 | 3,167 / 6,000 chars（52.8%）** |
| 写入落点分布 | **memory 132 次 : user 4 次 = 33:1** |
| 累计准入字符 | 33,134 chars（75 次 add 操作，均值 442 chars/条）|
| 成功写入时用量中位数 | **69%**（最高 99%）|
| ≥90% 用量时仍成功的写入 | **19 / 77** |
| 首次 over_budget 拒绝 | 2026-10-29（store 已 17,903/18,000）|

**读法**：容量上限**确实**会触发，但它触发的是「**你得先腾地方**」，
而不是「**这条不该进**」。模型收到拒绝后做的动作是 *patch 一条旧 entry 腾出空间*，
**然后把新内容写进去** —— 准入决策被降级成了「**在已有内容里选谁淘汰**」。

→ 真正的准入门必须在**写入之前**判断「值不值」，而不是在写入之后判断「放不放得下」。

---

## 二、六个准入判据（从 Hermes 自己的源码里挖出来的，不是发明的）

本机的准入政策**确实存在**，但它是一段 **prompt 文本**，不是运行时门禁。
来源：`~/.hermes/hermes-agent/agent/background_review.py::_MEMORY_ROUTING_BLOCK`（附 `#30220` 事故说明）
与 `~/.hermes/hermes-agent/tools/memory_tool.py` 的工具描述。

| 编号 | 判据 | 原文要点 | 本机是否运行时强制 |
|---|---|---|---|
| **A1 routing** | 一条事实只进一个库 | USER.md = 用户是谁（人格/偏好/风格/个人细节/对你行为的期待）；MEMORY.md = 你所处的**环境**事实（工具怪癖/项目约定/配置坑/路径/端点）。两条都写会把两个库都撑爆并挤掉重要事实 | ❌ 仅 prompt |
| **A2 grounding** | 只存**本轮对话里有据可查**的事实 | 绝不从话题/语气/用过的工具推断用户的性格/水平/角色/情绪/偏好；绝不把一次性请求变成常驻偏好 | ❌ 仅 prompt |
| **A3 standing** | 一次性 → 常驻需要显式标记 | 用户说「always / from now on / remember」或明确的常驻好恶（「我讨厌 X」「别再 Y」）| ❌ 仅 prompt |
| **A4 evidence** | 变更需要**证据** | 「干得顺」不是证据；证据 = 用户纠正过 / 失败后找到了有效做法 / 加载的技能是错的 | ❌ 仅 prompt |
| **A5 capacity** | 容量 | `memory_char_limit` / `user_char_limit` | ✅ 运行时强制 |
| **A6 supersession** | 取代应该是**替换**不是**并排** | 旧值不该继续活着 | ⚠️ 有 replace/patch/remove 工具，但实际用「就地更正」| ❌ |

**关键发现：A1–A4 全是 prompt 级指导，A5 是唯一的运行时门。**
→ 这就是本机记忆库「贴着上限走」的结构性原因。

---

## 三、本机实测的三个具体缺口

### 缺口 1：写入落点 33:1 偏向 MEMORY.md

```
target mix: {'memory': 132, 'user': 4}
```

USER.md 只用掉 52.8%，MEMORY.md 用掉 98.9% —— **不是内容不够，是分类判据没有落地**。
用户画像类事实（`用户偏好股票/ETF投资风格…`）本应在 USER.md，却躺在 MEMORY.md。

### 缺口 2：更正写成「并排」而不是「替换」

MEMORY.md 有 **7/41 条**内嵌更正（`实测修正` / `旧值…新值…` / `已废弃`），
典型形态：

```
我的TTS（2026-12-30 实测修正）：脚本早换了 —— 现在是 MiniMax speech-02-hd …
```

旧实现（MiMo voicedesign）虽然被标注「已废弃」，**但它仍占着字符预算**。
`replace` 工具存在，但用得少 → 旧事实与新事实**并排**在同一条 entry 里。

**这条的机制值得单列**：Hermes 的 `replace` 是「按 old_text 选一条 entry → 整条换掉」。
但**一条 entry 里往往包含多个事实**，换整条会丢掉别的正确事实，
于是模型退化成「在同一条里加一句『其实已改为 X』」——
**这不是模型的懒，是工具粒度与事实粒度不匹配**。

→ 修法方向：要么提供**事实级**（entry 内）替换，要么让 entry 从一开始就**一条一事实**。

### 缺口 3：唯一的运行时门是「容量」，不是「值不值」

本机 memory 工具在运行时会拦的只有：
- 注入/外泄模式（`threat pattern`）
- 分隔符错误
- 凭据掩码
- 容量超限
- 漂移（文件被外部改动）

**没有任何一条在说「这条不值得记」**。
全部 5 类拦截里，只有容量与准入沾边，而它的语义是「放不下」。

---

## 四、2026 年的可移植设计（文献基线）

已逐个核验 arXiv ID 真实存在（HTTP 200 + 标题匹配）：

### A-MAC（arXiv:2603.04549）—— 五因子准入打分

把记忆价值拆成**五个可解释因子**：

| 因子 | 含义 | 防止什么 |
|---|---|---|
| **U**tility | 对未来任务的潜在相关性 | 无用观察挤占容量 |
| **C**onfidence | 是否被对话证据支持 | **幻觉传播** |
| **N**ovelty | 语义新颖度 | 冗余重复 |
| **R**ecency | 时间衰减 | 陈旧事实 |
| **T**ype prior | 内容类型先验 | 把「任务进度」当事实存 |

`S(m) = Σ wᵢ·fᵢ(m)`，五项权重非负且和为 1；`S(m) ≥ θ` 才准入。
- LoCoMo 上 **F1 0.583**，比 LLM-native 记忆系统**延迟低 31%**
- 消融结论：**Type prior 是对可靠性影响最大的因子**
- 关键设计：**规则算 4 个因子 + 只用 1 次 LLM 评估 utility**（不是每次都问 LLM）

**可移植性最高的一点**：它把「准入」变成一个**可审计的打分**，不是一次不可解释的 LLM 判断。

### EGMW / Evidence-Gated Memory Writing（2026）

三个分数**同时**过阈才写：long-term utility / consistency with existing memory / evidence sufficiency。
- 记忆污染率下降 **67–70%**
- 任务准确率 **+6.7–8.4 pp**

### ConsistencyGate（arXiv:2607.22962）—— 用「自洽」而非「有用」做门

写前让 LLM 问 K 次某条事实是否被上下文支持，平均超过阈值 τ 才准入。
- 合成基准：污染 **50.0% → 1.2%（相对降 97.6%）**，召回保持 100%
- 真实对话基准：污染降 **31.8% / 26.6%**，准入精确率 +0.159 / +0.133
- ⚠️ 论文自己划清了边界：**只适合文档/工具支撑的写入，不适合多轮对话里自然浮现的记忆**

### AgentMemGate（arXiv:2610.07707）—— 按证据类型分流

把抽取出的陈述按**证据类型**分类，**推测类先不进正式库**，等确认后再提升。
- 污染 **87.5% → 0**，任务准确率 **65% → 95%**
- 诚实报告了残余瓶颈：**「字段匹配」——现实中很多推测匹配不到任何 profile 字段，根本到不了门**

### ADMIT（arXiv:2612.18217）—— 答案交付与记忆准入**分开**

一个反直觉但重要的设计：**允许 agent 给出「待验证」的答案，同时只把有证据支撑的值写入可复用记忆**。
- 词汇污染 **13.67% → 0**，EM 只掉 0.67 pp
- 同样零污染下，比「直接拒答」高 **5.56 pp**
- 机制：**答案路径与记忆路径分离**，被拒的值以 `UNVERIFIED` 状态保留

### 准入 vs 呈现（arXiv:2610.11188）—— 两个决策必须分开

论文把「记忆是否进入工作上下文」（**admission**）与「进入后怎么组织表达」（**presentation**）拆开：

- **FC**（factor-compiled）：整条 entry 评估后映射到类型化通道
- **PS**（permission-semantic）：把 entry 拆成**类型化单元**，再分到 6 个权限类别
  （5 个允许用途 + **deny**），deny 单元**不进入生成 prompt**

关键结论：
- **presentation 单独做，收益很小**。verdict-shared 对照实验（同一批裁决、同一批内容，只改渲染）里
  唯一 nominally significant 的格子（+4.0pp, p=.043）**过不了 BH 校正**（q=.39），主检验 **0/4 显著**。
- 真正起作用的是**改变「哪些记忆内容进入上下文」**。
- ⚠️ 论文自己标了边界：只对测过的两种渲染成立；**不宣称 presentation 一般性无用**。

> **本机对照**：Hermes 的 MEMORY.md/USER.md 分库**已经是一种「按类型分流」**，
> 但它分的是**写在哪里**，不是**能不能进入上下文** —— 两码事。

### 记忆即中间件（arXiv:2609.32091，IBM Research）

把记忆层提为一等公民中间件，列出六个系统挑战，其中两条对本机直接相关：

- **write-path consistency**：写路径必须是**对账问题**，而不是「盲目 append」——
  决策集是 {add, update, merge, supersede, quarantine, reject}，**不是 {add}**
- **read-your-writes / monotonic reads 的记忆版本**：两条记忆状态「等价」的判据是
  **行为等价**（ induce the same agent behavior ），不是字节等价

不同记忆类型的**写语义不同**：facts 是 update，episodes 是 immutable，procedures 是 consolidate。

### 记忆中心持续学习（arXiv:2609.29357）

**准入门 = 可塑性边界**（plasticity boundary）：
> 写太松 → 积累偶然/冗余/错误观察，随时间增加干扰
> 写太紧 → 丢掉了本可以支撑后续适应的经验

两条都坏，所以准入阈值本身是**权衡**，不是「越高越好」。

---

## 五、给本机 Hermes 的可落地动作

### 动作 1：把准入判据从 prompt 变成**可执行的门禁**（最高杠杆）

现状：`_MEMORY_ROUTING_BLOCK` 是一段给模型看的文字。
改法（**不改 Hermes 源码**，在技能层实现）：写一个 `memory_admission_gate.py`，
对候选 entry 逐条跑 A1–A4，命中即**建议**降级/改写/拒绝。

**为什么这个顺序重要**：文献一致显示（EGMW / ConsistencyGate / ADMIT），
**写前门禁的效果远好于写后清理**；而 ADMIT 进一步说明，
**门禁拒绝不应该等于拒答** —— 答案和记忆是两条路。

### 动作 2：把「更正」改成**替换**，并且让 entry 一条一事实

当前 A6 缺口（7/41 内嵌更正）是可以直接消掉的：
- 发现「已废弃/旧值/原为」类更正 → 建议用 `memory` 的 `replace` 整条换掉
- 长期方向：entry 粒度 = 事实粒度，这样 `replace` 才安全

### 动作 3：给写入落点加**平衡检查**

本机 33:1 的落点偏差，说明 A1 判据没落地。
可执行形式：写入 USER.md 前先问「这条是**关于用户**还是**关于环境**」；
若 USER.md 余量充足而 MEMORY.md 已 >80%，**优先放 USER.md**。

### 动作 4：分清「容量告警」和「准入告警」

本机 MEMORY.md 已 **98.9%**（余量 200 chars），
**下一次写入必然触发 over_budget 拒绝**。
但触发时模型会做的动作是「patch 一条旧的腾空间」，**不是「这条不该进」**。
→ 手动清理时**按准入判据挑该淘汰的**（过时、无证据、一次性），
   而不是按「最老的」或「最长的」。

---

## 六、脚本

### `scripts/mem_admission_audit.py` —— 只读准入审计

```bash
python3 ~/.hermes/skills/research/agent-memory-admission-2026/scripts/mem_admission_audit.py
```

按 A1–A8 八条判据审计 `~/.hermes/memories/`（MEMORY.md + USER.md）：
A1 routing / A1 duplication / A3 standing / A4 evidence / A5 capacity /
A6 supersession-as-correction / A7 duplicate headings / A8 secrets。

**只读保证**：负控里有 `D5 auditor is read-only`（跑两遍对比 `memories/` 下每个文件的大小）。

支持 `--json`（输出 `<<<JSON>>>` 块）与环境变量覆盖
（`HERMES_AUDIT_MEM_DIR` / `HERMES_AUDIT_LIMIT_MEM` / `HERMES_AUDIT_LIMIT_USR`），
负控正是靠这些覆盖来跑变异测试。

**容量口径与 Hermes 完全一致**：`len(ENTRY_DELIMITER.join(entries))`，
分隔符是 `"\n\u00a7\n"`（`tools/memory_tool_store.py`）。
**不要用文件字节数** —— 中文下两者差 1.6 倍（本机 17,800 chars vs 29,393 bytes）。

### `scripts/memory_admission_negative_test.py` —— 负控（28 项）

```bash
python3 ~/.hermes/skills/research/agent-memory-admission-2026/scripts/memory_admission_negative_test.py
```

六层结构：
- **A 构造反例**（8）：fixture 复现手工答案（容量/路由/一次性/更正）
- **B 真实安装已知阳性**（4）：本机已知真件必须被检出
- **C 变异真实数据**（4）：改数据 → 结果必须翻 → 改回去 → 翻回来
- **D 通用不变量**（5）：每条 finding 有非空 detail / 计数与列表一致 / 空输入不崩 / 只读
- **E 修复项回归**（4）：每个已修 bug 一条行为级断言
- **F 新增不变量**（3）：确定性 / finding 只引用存在的库 / 近重复阈值

---

## 七、方法论沉淀（本轮新增）

### ★ 1. 「上限没变」是证明「准入是瓶颈」的必要条件

第一版增长轨迹脚本只匹配 `*.md`，于是把 **USER.md 当成 MEMORY.md 的历史快照**比较，
得出「+7316 字符/天，2 天填满」——**完全是错的**。

修正后（含 `.bak-*` 快照）真实轨迹是：

| 快照 | 日期 | chars | entries | avg entry |
|---|---|---|---|---|
| MEMORY.md.bak-prune-20261029 | 2026-10-29 | 17,303 | 54 | 317.5 |
| MEMORY.md.bak-prune-20261206 | 2026-10-31 | 17,977 | 48 | 371.6 |
| MEMORY.md.bak-optimize-20261211_083739 | 2026-12-09 | 17,901 | 42 | 423.3 |
| MEMORY.md（当前） | 2027-01-02 | 17,800 | 41 | 431.2 |

**真实结论**：字符数**三个月纹丝不动**（17.3k→17.8k），条目数**反而下降**（54→41），
但**单条平均长度从 317 涨到 431**。
→ 这个库**不是「写太多」**，是「**同样的额度被越来越长的条目占满**」：
**每条 entry 塞了更多事实，且更倾向于用就地更正把旧事实留在原地**。

> **通用教训：审计「增长」之前，先确认你比较的是**同一个量的两个时间点**。
> 把两个不同的库当时间序列比较，会得出「每天涨 7000 字符」的耸人结论。
> → **先按「同一文件名的多个快照」分组，再排序。**

### ★ 2. 「先查工具的 schema 描述」是找到准入政策最快的路

本机准入政策（A1–A4）不在任何配置文件里，也不在任何文档里 ——
它在 `tools/memory_tool.py` 的**工具描述字符串**和
`agent/background_review.py` 的**prompt 常量**里。

**grep 关键词 `salien|importance|worth|admission` 在 memory_tool 里只有 1 条命中，
而且是工具描述里的 `SKIP: trivial/obvious info…`** —— 靠 grep 不容易定位。

**最快的路**：直接读 `memory_tool` 的 **schema 描述**和它的 **SKIP 段**，
那才是模型真正看到的「什么该记什么不该记」。

### ★ 3. 别用全语料 grep 找「失败」—— 会命中我自己的审计脚本

第一版统计 over_budget 拒绝时，用了
`WHERE content LIKE '%would exceed the limit%'`，
结果 **27 条命中里绝大多数是本轮自己跑的脚本输出**（脚本 echo 了那些字符串）。

正确做法：**用 call_id 关联**（assistant 的 `tool_calls[].id` → tool 行的 `tool_call_id`），
只统计**真的 memory 工具**的结果，再按结果形状分类。

> **通用教训：审计语料时，任何「关键词命中」都要先确认命中的是被审对象**。
> 审计器自己的输出会污染语料 —— 这是 2026-12-30「自指污染」的同一个坑。

### ★ 4. 结果 payload 的「形状」比「字段名」更可靠

本机 memory 工具的失败结果**有时没有 `failure_class` 字段**，只有
`{"success": false, "error": "<文本>", "usage": "17,903/18,000"}`。
而且有时前面还带一行人类可读前缀：`[memory] add on memory FAILED: ...`。

第一版按 `obj.get("failure_class")` 分类 → 全部归到 `error` → **over_budget 报 0 起**，
差点得出「容量门从未触发」的错误结论。

修正：按**错误文本 + Hermes 自己的词汇**分类，并写一个能跳过前缀的 JSON 提取器。
→ 修正后 **over_budget 19 起**（2026-10 起集中在 10-29/10-30 两轮）。

### ★ 5. 「写入门」的判据方向要按文献方向，不要按直觉

本轮一个容易犯的反直觉错：**把「有用了才写」当准入判据**。
ConsistencyGate 明确说明它**只适合文档/工具支撑的写入**，
对多轮对话里自然浮现的记忆不适用 —— 那类记忆本来就没有「文档证据」。

→ 准入判据要**按来源分流**：
  - 文档/工具支撑 → 用 **faithfulness / evidence**（ConsistencyGate、ADMIT）
  - 对话浮现 → 用 **utility / novelty / type prior**（A-MAC）

### ★ 6. 负控断言要检查**单位**

本轮 B1 断言写的是 `0.90 <= usage_pct <= 1.0`，实际 `usage_pct` 是**百分数**（98.9）→ FAIL。
这是**断言写错**，不是审计器有 bug。

判别方法（沿用 2026-01-01 的教训）：
- 看失败数字**是否符合机制的物理方向**（98.9 与 [0.9,1.0] 差了两个数量级 → 单位问题）
- 断言与被测代码冲突时，**先怀疑自己的 fixture 和单位**

---

## 八、来源

- arXiv:2603.04549 — Adaptive Memory Admission Control for LLM Agents (A-MAC)
- arXiv:2610.11188 — What to Admit and How to Present: Governing Persistent Memory in LLM Agents
- arXiv:2609.32091 — Memory as Middleware for Self-Improving AI Agents (IBM Research)
- arXiv:2607.22962 — ConsistencyGate: Preventing Memory Contamination via Self-Consistency Admission Control
- arXiv:2610.07707 — AgentMemGate: Addressing Speculation Contamination in Conversational Assistant Memory
- arXiv:2612.18217 — ADMIT: Support-Gated Memory-Write Admission for Document QA Agents (NeurIPS 2026)
- arXiv:2605.16746 — State Contamination in Memory-Augmented LLM Agents
- arXiv:2609.29357 — Memory-Centric Continual Learning for AI Agents
- arXiv:2610.07100 — When to Remember, When to Abstain: Category-Conditioned Retention
- arXiv:2609.36976 — AMU: Admission and Memory Update for Personalized Conversations
- https://openchamber.dev/blog/agent-memory-research/ — 三年综述（EGMW 67–70% 污染下降数据源）
- https://menuagentic.com/deep-dives/memory-and-context/memory-write-path-architectures/ — 写路径架构总览
- 本机源码：`~/.hermes/hermes-agent/agent/background_review.py`、`tools/memory_tool.py`、
  `tools/memory_tool_store.py`、`tests/agent/test_background_review_memory_scope.py`
