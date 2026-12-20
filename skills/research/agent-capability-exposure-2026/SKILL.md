---
name: agent-capability-exposure-2026
description: Agent能力暴露层——"该让模型看见哪些技能/工具"的检索与预算控制。含候选集深度K的BoR机会校正度量、body-resident路由信号、混合稀疏+稠密检索、fail-open回退。Use when designing or auditing how many skills/tools a model sees per turn, or diagnosing skill-routing misses and prompt bloat.
description_zh: Agent能力暴露层——该让模型看见哪些技能/工具的检索与预算控制。含BoR机会校正深度度量、body-resident路由信号、fail-open回退。
trigger: 技能检索|skill检索|skill routing|工具检索|tool retrieval|候选集深度|shortlist depth|BoR|Bits-over-Random|能力暴露|capability exposure|工具预筛|tool pre-filter|技能预筛|skill pre-filter|目录规模|toolset scaling|路由准确率|routing accuracy|索引开销|index token|skills index
owner: self-evolution
created: 2026-12-21
updated: 2026-12-21
type: research
paper: |
  arXiv:2605.24660 (BoR chance-corrected shortlist depth, Meta Platforms) /
  arXiv:2609.22218 (Toollery, candidate compression, Huawei) /
  arXiv:2602.17046 (ITR, instruction+tool retrieval) /
  arXiv:2605.05726 (SkillRet benchmark) /
  arXiv:2603.22455 (SkillRouter, body-resident routing signal) /
  arXiv:2607.15593 (Alibaba Cloud MCP gateway, hybrid retrieval) /
  arXiv:2503.01763 (ToolRet, retrieval models aren't tool-savvy)
tags: [skill-routing, tool-retrieval, context-budget, retrieval-depth, hermes-self-improvement, pre-filter]
related_skills: |
  research/agent-context-compression-policy (压什么/何时压) /
  research/kv-cache-compaction-2026 (推理层KV淘汰) /
  research/tool-call-uplift-gating (调了有没有用——本技能是"该看见哪些") /
  research/agent-skills-standard (SKILL.md开放标准与description质量) /
  research/kitsune-mcp (运行时动态挂载MCP工具) /
  research/agent-retrieval-barrier-2026 (检索轴上的间接注入面)
---

# Agent 能力暴露层：模型每轮该看见哪些技能/工具

## 与既有技能的分工（先看这个，避免重复）

这条平面此前**完全空白**，它填的是"暴露层"——在模型看到任何东西之前，先决定它看到什么：

| 技能 | 回答的问题 | 层次 |
|---|---|---|
| **本技能** | **模型该看见哪些能力？** | 暴露/检索层 |
| `tool-call-uplift-gating` | 这次调用**该不该做**、调了有没有用 | 调用层 |
| `agent-context-compression-policy` | 历史内容**压什么/何时压/压多少** | 压缩层 |
| `kv-cache-compaction-2026` | 推理层 KV 里哪些条目可扔 | 推理层 |
| `kitsune-mcp` | 运行时怎么**挂载/卸载** MCP 工具 | 运行时 |
| `agent-skills-standard` | SKILL.md **格式与分发**标准 | 元数据 |

关键区别：前四者都在"模型已经看见了之后"做优化，本技能在"看见之前"。

---

## 0. 一句话核心结论

> **能力目录越大，模型越差**——但缩小目录不能靠删技能，要靠**检索**，而且**检索必须 fail-open**。
>
> 删技能是精确的（零召回损失）但不可扩展；检索可扩展但**会丢召回**，所以必须有"零命中 → 回退全量"的闸门。

---

## 1. 本机实测：Hermes 每轮在为什么付钱

用 Hermes 自己的构建器测（不是重写模拟）：

```bash
cd ~/.hermes/hermes-agent && ./.venv/bin/python -c "
from agent import prompt_builder as pb
from pathlib import Path
out = pb.build_skills_system_prompt(
    skills_dir_override=Path('/home/saber/.hermes/skills'),
    available_tools={'skills_list','skill_view','skill_manage'})
print(len(out), 'bytes ≈', len(out)//4, 'tokens/prompt')"
```

**实测结果（2026-12-21）：**

| 项 | 实测值 |
|---|---|
| 索引技能数 | 1308 个 SKILL.md（去重后 1203 个唯一 name） |
| 索引体积 | **116,516 字节 ≈ 29,129 token/每轮 prompt** |
| 最大单一类别 | `red-teaming/mukul975-Anthropic-Cybersecurity-Skills-77d5d9d/skills` |
| 该类别占比 | **68%（79,189 字节 ≈ 19,797 token）** —— 754 个 vendored 安全语料，与日常任务无关 |
| 剩余全部 | ≈ 9,332 token |

**Hermes 当前的唯一压缩手段是"静态类别降级"**：
`compact_categories` → `agent/coding_context.py::coding_compact_skill_categories`，
它由 **coding posture**（是不是在写代码）推导，**与当前任务无关**。
非 coding 场景下它是空集 → **全量渲染**。

也就是说：Hermes 目前**没有任何按请求相关性做的技能预筛**。

---

## 2. 文献给出的四条硬数据

### 2.1 全库提示的成本与收益是负的（Toollery, arXiv:2609.22218, 华为）

BFCL-V4 实测（443 个工具）：

| 设置 | 候选数 | 输入 token | 延迟 | 准确率 |
|---|---|---|---|---|
| 全库提示 | 443 | **57.0K** | 8.4s | .703 |
| 原始 spec top-10 | 10 | 2.7K | 2.8s | .834 |
| **Toollery top-10** | 10 | **2.1K** | **1.6s** | **.837** |

**候选集缩小 40 倍，延迟降到 1/5，准确率反而更高**（更多 distractor 会让模型选错）。
SkillRouter 规模（~79K 能力）下全库提示需要 **43.1M input token/请求**，根本不可行。

### 2.2 指令+工具占掉 agent 上下文的 90%（ITR, arXiv:2602.17046）

> "system instructions and tools consuming 90% of available tokens"

ITR 把**指令本身也当可检索资源**，实测：per-step context token −95%，工具路由相对提升 +32%，端到端 episode 成本 −70%。
10 轮 episode：单体上下文 2.2M → ITR 15K token（**147×**）。

关键设计（可直接抄）：**always-on safety overlay** + **confidence-gated fallback**——
安全策略永远在 prompt 里，检索只在"非安全"部分做裁剪。

### 2.3 检索深度 K 本身是一等设计变量（BoR, arXiv:2605.24660, Meta）

`Bits-over-Random (BoR) = log2(P_obs / P_rand)` —— 机会校正：
"在深度 K 下命中，是否显著好于**同深度随机选**"。

因为 `P_rand` 随 K 增长，**奖励随深度自动衰减**，不需要手工设计深度惩罚。

实测：
- **BFCL（370 工具）**：RL agent `K=7.4` 拿到 **90.3%** 覆盖，几乎等于固定 K=50 的 90.8%，**深度少 7 倍**。
- **ToolBench（3,251 工具）**：固定 K=5 总覆盖更高（64.7% vs 61.9%），但**难查询全军覆没**（正确答案排在第 6–20 名时找到 0%）；BoR agent **靠加深找到 16.7%**。
- **下游验证（Claude Sonnet 4.6）**：自适应短名单让模型**选对工具**也从 87.1% → **93.1%**；中难度查询 60.9% → **76.8%**。

> ★ **这是本主题最重要的可迁移结论**：
> **固定 K 是错的**。简单查询 1 个就够，难查询必须加深。
> 一个"永远 top-5"的预筛，在难查询上召回为 0，而且**你不会知道**——除非你去测。

**BoR 还能抓出坏掉的检索器**：论文里 9 个条件中有 1 个是被 BoR 标记出来的 scorer 故障，其它指标全部漏过。

### 2.4 路由信号在 body 里，不在 description 里（SkillRouter, arXiv:2603.22455）

在 ~80K 技能的 SkillRouter 基准上：

| 设置 | 路由准确率 |
|---|---|
| 隐藏 body（progressive disclosure，只给 name+desc） | **掉 37–44 个百分点** |
| body-distilled description | 仍低于全字段路由 7–21 点 |
| 只用 metadata 训练的 encoder | 低于其全字段对应物 14.0 点 |

SkillRouter 自己的 1.2B body-aware retrieve-and-rerank：**Hit@1 74.0%**，
比最强 base pipeline 参数少 **13×**、快 **5.8×**。

> ★ 这条直接挑战 agentskills.io 标准的"progressive disclosure 只给 description"做法。
> **结论不是"要把 body 全塞进 prompt"**（那更贵），而是**检索时要用 body 建索引，呈现时才用 description**。

---

## 3. 混合检索：稀疏信号不能丢（Alibaba Cloud MCP Gateway, arXiv:2607.15593）

N=3,616 工具时的 Recall@15：

| 检索方式 | Recall@15 |
|---|---|
| **混合（语义+词法）** | **98.2%** |
| 纯稠密（RAG-MCP） | 83.1% |
| ToolLLM（在 ToolBench 上微调的） | 78.6% |
| 纯稀疏（BM25） | 67.7% |

原因：**工具名里编码了领域标识符和参数名，稠密编码器容易漏掉**。
在通用描述的 ToolBench 上，混合仍 ≥ 纯稠密（97.5% vs 95.5%）——**加词法信号不会伤**。

工程要点：
- 网关侧**确定性**混合匹配（非 LLM 选型）：延迟 202–243ms，Top-15 在 3,616 工具下仍 >98%。
- **Top-15 是拐点**：Top-10→Top-15 有明显增益，再往上收益平。
- **knowledge caching 补全前置工具链**：依赖缓存返回完整 prerequisite 链（100% 完整度）。
- **LRU 语义缓存**把推荐延迟平均降低最多 60%。
- 生产里有一类 **weak-semantic 查询**（如只给 ID）：语义信号太稀疏，需要专门处理。
- 微调过的检索器**不泛化**到真实云目录（ToolLLM 在自己基准上近满分，到 3616 个真实工具掉到 78.6%）。

> ★ **不要微调，要混合**。真实目录天天变，微调不现实。

---

## 4. 检索器本身也不简单（ToolRet / SkillRet）

- **ToolRet**（arXiv:2503.01763, ACL 2025）：7.6K 检索任务 / 43K 工具。
  **在 MTEB/BEIR 上很强的 IR 模型在工具检索上全部 <35% Completeness@10、<52% Recall@10**。
  → 常规 IR 基准的高分**不能**外推到能力检索。
- **SkillRet**（arXiv:2605.05726）：17,810 个公开技能 / 63,259 训练样本 / 4,997 评测查询，
  带 6 大类 18 子类两级标签。
  - 微调让 NDCG@10 相对最强既有检索器 **+13.1**、相对最强现成检索器 **+16.9**。
  - **增益来自"能在长而吵的查询里聚焦到那几行技能相关信号"**。
  - 重排只在**第一阶段还有空间时**有效；底模变强后边际收益递减。
- **SWE-Skills-Bench**：多数公开技能**几乎不提升 pass rate**。
  → 技能"有用"和技能"该被检索到"是两个问题，别混。

---

## 5. 本机实测：可直接落地的部分

配套脚本：`scripts/skill_prefilter.py`（纯 stdlib，离线，无网络，无模型）

### 5.1 用法

```bash
cd ~/.hermes/skills/research/agent-capability-exposure-2026/scripts

python3 skill_prefilter.py audit              # 索引 token 成本，按类别拆
python3 skill_prefilter.py rank "查询词" --top-k 10 --body-chars 1200
python3 skill_prefilter.py eval --top-k 5 --body-chars 1200   # 路由命中率
python3 skill_prefilter.py suggest            # 该改什么，给具体数字
```

### 5.2 实测路由命中率（25 条中英混合探针，见 `scripts/probes.json`）

| 配置 | top1 | top3 | top5 | top10 |
|---|---|---|---|---|
| desc@60（Hermes 默认），无 body | 32% | 36% | 48% | 60% |
| desc@60 + body 1200 | 32% | **52%** | **60%** | 64% |
| desc@1024，无 body | 36% | 40% | 40% | 64% |
| desc@1024 + body 1200 | **36%** | **52%** | **64%** | 64% |

**两个实测结论：**

1. **body 索引是最大杠杆**（top3 36%→52%，top5 48%→60%）。
   与 SkillRouter 的 body-resident 结论一致，**在本机 1203 技能规模上独立复现**。
2. **只加宽 description（60→1024）几乎不涨召回**（top3 36%→40%，top5 反而 48%→40%）。
   宽 description 增加的是噪声，不是信号。
   → **要建索引就用 body，要呈现才用 description。**（恰好是 SkillRouter 的做法）

### 5.3 三条实测踩坑（都是脚本负例跑出来的，不是猜的）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | **中文查询全部返回空** | `[一-鿿]` 切单字 + `len>1` 过滤 → 中文 token 全被丢弃 | CJK 改成 **unigram + bigram**（bigram 正好命中"茅台""五粮液"这类 2 字词） |
| 2 | **空查询报告"100% smaller"** | 空候选集被当成"极致优化"，实为**fail-closed** | 空命中 → **fail-open 回退全量**，`reduction` 报 0.0 而非 1.0 |
| 3 | **重复技能挤掉正确技能** | `research/research/` 是 66 个**逐字节相同**的镜像副本（912K） | 按 frontmatter `name` 去重（对齐 Hermes 的 "first entry per name wins"） |

> ★ 坑 #1 和 #3 都是**只有跑反例才会暴露**的 bug：
> 跑真实安装的探测脚本永远发现不了自己的问题。
> **中文查询必须单独测**，否则你会得到一个"对英文有效、对本机主力语言是空操作"的预筛器。

### 5.4 具体的省法（本机）

`suggest` 实测输出：

```
now        : 1203 skills, ≈30,371 tok/prompt (desc_limit=60)
Candidate categories to EXCLUDE (share > 30% of the index):
  - red-teaming/mukul975-Anthropic-Cybersecurity-Skills-77d5d9d/skills
      754 skills, ≈20,116 tok, 66.2% of index
after exclusion: ≈10,254 tok/prompt (66.2% smaller)
```

三条可选路径（都可逆）：

1. **把目录移出 skills root**（`~/.hermes/skills-offsite/`）——Hermes 只索引 root 下的 SKILL.md。
   省 66.2%，**零召回损失**（这个语料本来就不该被日常触发）。
2. **调 `skills.index_desc_limit`**（config.yaml，60..1024）——路由宽度 ↔ token 的旋钮。
   但按 5.2 的实测，**加宽 description 单独用几乎不涨召回**，别指望它既省又准。
3. **在索引渲染前加相关性预筛**——`skill_prefilter.py rank` 是可用参考实现。

> ⚠️ **本技能不自动改配置**。第 1 条涉及移动用户目录、第 2 条改 config.yaml，
> 都应由用户确认后再执行（移动目录会让那 754 个技能对 agent 不可见）。

---

## 6. 落地到 Hermes 的架构建议

### 6.1 位置：放在"渲染索引"之前，不是之后

```
用户请求
  → ① 相关性预筛（检索层，本技能）    ← 新增
  → ② 渲染 skills index（现有 _render_skills_index）
  → ③ 模型选择 + skill_view
```

**关键约束：③ 的 `skill_view` 必须仍然能加载任何技能。**
预筛只决定"**索引里列哪些**"，不决定"**能不能加载**"。
这和 Hermes 现有的 `compact_categories` 语义一致（"nothing is ever hidden"）——
降级是"名字还在、描述没了"，不是"技能消失了"。

### 6.2 三条必须遵守的规则

1. **fail-open**：检索零命中 → 回退全量索引。
   空候选集比全量更糟（agent 看不到任何技能）。
2. **never hide**：预筛后被移出索引的技能仍必须 `skill_view` 得到。
   只隐藏"描述"，不隐藏"能力"。
3. **always-on safety overlay**（ITR 的做法）：
   安全相关技能（`agent-runtime-guardrails`、`llm-security` 等）
   **永不被预筛掉**——像安全策略一样常驻。

### 6.3 深度 K 用 BoR 决定，不要拍脑袋

- 简单查询 K 小，难查询 K 大。
- **K 应该是被测出来的**，不是被默认的。
- 用 `skill_prefilter.py eval` 定期跑探针，看 top-k 命中率。
- 若某类查询长期 miss，**加深度**，而不是加宽 description。

### 6.4 稀疏 + 稠密，别只上一种

按 3 节：混合 > 纯稠密 > 微调。
纯 BM25 会漏掉语义近义（"番茄小说章节上传" vs "fanqie chapter draft"），
纯稠密会漏掉领域标识符（工具名里的 `qbt`、参数名）。
离线可用的组合：**BM25 + CJK bigram**（本脚本），再叠加嵌入模型（若本机有）。

---

## 7. 与 Hermes 现有机制的冲突点（诚实记录）

| Hermes 现状 | 与本主题的冲突 | 建议 |
|---|---|---|
| `compact_categories` 由 coding posture 推导 | 与当前任务无关，非 coding 场景全量渲染 | 增加"相关性降级"维度，**与现有机制叠加而非替换** |
| `index_desc_limit` 默认 60 | 1057/1203 个 description 被截断，**67 个的 CJK 触发词被截掉**（含 `douyin-tool` 的"抖音/douyin"） | 触发词**前置**到 description 开头（比加宽 limit 更省） |
| 索引去重按 frontmatter name | 本机 `research/research/` 66 个重复副本，虽被去重但仍占磁盘与扫描时间 | 清理镜像目录（912K） |
| `skill_view` 加载全部技能 | ✅ 符合 "never hide" 原则 | 保持 |

**本机已量化的 description 截断代价：**

```
技能数: 1203
description 被 60 字符截断的: 1057 / 1203 (87.9%)
  其中被截掉的尾部含 CJK 触发词的: 67
```

`douyin-tool` 的完整 description 是 344 字符，触发词"抖音/douyin"在**最末尾**——
截到 60 字符后是：
```
'Use when reading Douyin (TikTok China) video comments, fetc…'
```
**中文触发词完全消失。**

> ★ 这是一个**独立的、可立即修复**的发现，且与是否上预筛无关：
> **触发词要写在 description 最前面**（agentskills.io 标准也要求 description 写成
> "Use when <触发条件>"，但没说触发条件要放最前）。

---

## 8. 反例清单（照着测，别只跑happy path）

新写一个预筛器时，**必须**测这些：

1. **空查询** → 必须 fail-open，不能报"100% 优化"。
2. **中文查询**（2 字词、4 字词、混合中英）→ 必须有召回。
3. **同义词/改写**（不共享任何字面 token）→ 暴露词法检索的固有上限。
4. **重复 name 的多个目录** → 去重后不得挤掉正确项。
5. **无 description 的技能** → 不能崩，且要有兜底。
6. **触发词在 description 末尾的技能** → 60 字符截断后是否还可达。
7. **Vendored 大语料** → 检查它是否劫持召回（本机：安全语料曾把 PDF 请求导向 `analyzing-pdf-malware-*`）。

---

## 9. 来源

| 来源 | 关键数据 |
|---|---|
| arXiv:2605.24660 — *How Many Tools Should an LLM Agent See? A Chance-Corrected Answer* (Meta) | BoR 定义；BFCL K=7.4→90.3%；ToolBench 难查询 0%→16.7%；下游 87.1%→93.1% |
| arXiv:2609.22218 — *Toollery: Scaling LLM Agents to Thousands of Skills and Tools* (华为) | 443 工具 57.0K→2.1K token；8.4s→1.6s；准确率 .703→.837；79K 规模全库需 43.1M token |
| arXiv:2602.17046 — *Instruction-Tool Retrieval (ITR)* | 指令+工具占 90% 上下文；per-step token −95%；路由 +32%；episode 成本 −70%；safety overlay + confidence-gated fallback |
| arXiv:2603.22455 — *SkillRouter* (v5, 2026-07-20) | 隐藏 body 掉 37–44pp；body-distilled 仍差 7–21pp；metadata-only encoder 差 14.0pp；Hit@1 74.0%，13× 参数少、5.8× 快 |
| arXiv:2605.05726 — *SkillRet* | 17,810 技能 / 63,259 训练 / 4,997 评测；NDCG@10 +13.1 / +16.9；重排边际收益递减 |
| arXiv:2607.15593 — *Scalable LLM Agent Tool Access in the Cloud* (阿里云) | N=3616 Recall@15：混合 98.2% vs 稠密 83.1% vs ToolLLM 78.6% vs BM25 67.7%；Top-15 拐点；延迟 202–243ms |
| arXiv:2503.01763 — *Retrieval Models Aren't Tool-Savvy* (ACL 2025) | 工具检索上所有 IR 模型 Completeness@10 <35%、Recall@10 <52% |
| 本机实测 (2026-12-21) | 索引 116,516 B ≈ 29,129 token/轮；red-teaming 语料占 68%；路由 top3 36%→52%（加 body）；1057/1203 描述被截断、67 个丢 CJK 触发词 |

---

## 10. 一页速查

```
问题：模型每轮该看见哪些技能/工具？
  ↓
先量成本：build_skills_system_prompt() 的字节数 → token
  ↓
成本高？→ 分两类处理
  ├─ 语料类（vendored/无关目录，占比大）→ 直接移出 root，零召回损失
  └─ 真实技能类 → 检索预筛
  ↓
检索层设计
  ├─ 索引用 body（SkillRouter：隐藏 body 掉 37–44pp）← 最大杠杆
  ├─ 呈现用 description（避免上下文爆炸）
  ├─ 混合 稀疏+稠密（N=3616：98.2% vs 83.1%）
  ├─ 深度 K 用 BoR 机会校正，别固定（难查询 0%→16.7%）
  └─ ★ fail-open：零命中回退全量
  ↓
必须常驻：安全类技能（never hide）
  ↓
验收：用 eval 探针测 top-k 命中率，别只看"省了多少 token"
```
