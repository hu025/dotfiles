---
name: agent-prompt-cache-geometry-2026
description: Use when agent input cost is high, cache hit rate looks healthy but spend is not falling, a skill/memory change silently resets the prompt cache, or you need to know WHERE the cached prefix ends. Covers prompt-cache geometry (Frames/PORTAL/TokenPilot 2026), cache-write spend decomposition, skills-index churn cost, and a runnable read-only auditor for Hermes state.db.
triggers: [prompt cache, prefix cache, 缓存, 缓存命中, cache hit rate, cache geometry, prefix stability, prefix 稳定, 缓存失效, cache invalidation, cache write, 缓存写入, cache spend, 缓存开销, prompt assembly, system prompt 组装, 技能索引, skills index, churn, 前缀漂移, token 账单, 缓存账单, agent 成本, token cost, prompt prefix, cache bill, cache miss, 缓存未命中, KV cache, 缓存复用, prompt 缓存几何, 缓存审计, cache audit, stable prefix, 稳定前缀]
owner: hermes-evolution
created: 2026-12-26
updated: 2026-12-26
paper: arXiv:2612.25352 (Frames, prompt cache as a third category of agent context) / arXiv:2612.11419 (Residency Is Not Enough, IBM Research) / arXiv:2612.19499 (PORTAL) / EMNLP 2026 Findings 19034 (TokenPilot)
tags: [prompt-cache, prefix-stability, cache-geometry, cache-write-spend, skills-index-churn, token-cost, cost-attribution, observability]
related_work: skills/research/agent-finops (缓存定价与摊销归因) / skills/research/agent-context-compression-policy (压什么何时压) / skills/research/kv-cache-compaction-2026 (推理层KV淘汰) / skills/research/agent-capability-exposure-2026 (该让模型看见哪些技能) / skills/research/agent-parallel-tool-economics-2026 (工具调用经济学) / skills/research/agent-memory-supersession-2026 / skills/hermes-optimization
---

# Agent Prompt-Cache Geometry (2026)

## 核心论点

**命中率高 ≠ 省钱。** 缓存写入按 1.25×（5m 档）或 2.0×（1h 档）计价，读取只要 0.05–0.10×。
Frames（arXiv:2612.25352）在 206,753 次生产调用上量到：**89.9% 的 prompt token 来自缓存，
但 9.3% 的写入 token 吃掉了 54–68% 的 input 支出**。一个命中率看板会把这种 agent 报成"健康"，
而它大部分 input 预算其实花在自己造成的重写上。

因此**正确的指标不是命中率，而是「哪些重写是我自己造成的、能不能避免」**。

## 三层术语（别混）

| 层 | 决定什么 | 代表工作 |
|---|---|---|
| 缓存**几何**（geometry） | prompt 的**字节布局**：什么在前、什么会变 | Frames、PORTAL、TokenPilot、本技能 |
| 缓存**生命周期**（TTL/亲和） | 条目**活多久、路由到哪** | llm-d/ThunderAgent、Frames 的 lifetime/scope |
| 缓存**归因**（economics） | 一次 miss 的**原因与成本** | Frames 的 ledger、Hermes 的 miss.py |

本技能只管第一层。第二层 Hermes 已做得很好（`agent/prompt_cache_scope.py`、
`prompt_cache_lifecycle/tier.py` 的 auto TTL、`sibling_cache_scope` 子代理亲和路由）。

## 本机实测（2026-12-26，Hermes v1.1.0）

全部数据来自本机真实产物（`~/.hermes/state.db`），非估算。用
`scripts/prompt_cache_geometry_audit.py` 复现。

### 1. 支出分解：写缓存占 16.4%

| 项 | token | 支出占比 |
|---|---|---|
| cache_read | 3,077,401,685 | 50.20% |
| cache_write | 80,502,005 | **16.41%** |
| input | 149,668,728 | 24.41% |
| output | 11,010,553 | 8.98% |

分源看差异极大：**cron 写了 80,053,710 个 write token（占全机写入的 99.5%），
占自己支出的 28.5%；qqbot / weixin / napcat / feishu 全部写 0**。

> 诚实边界：这台机器当前主路由是 MiniMax（`openai_spec`，无 cache_write 计费），
> 所以写入现在不额外收费——**写入占比是结构事实，不是当前账单**。
> 5–9 月那段时间走的是另一条路由，写入是真花钱的：2026-05 cron 的写入占当月支出 51.4%。

**写而永不读**：26 个 session 写了 872,255 个 token 后再没读回（read×3 < write），
按 1.25× 折算 1,090,318 的支出等价量——纯浪费。

### 2. 前缀几何：技能索引是最大的前缀杀手

当前 prompt 长 145,148 字符，其中：

- **稳定头只有 11,058 字符（7.6%）**
- **技能索引 116,348 字符（80.2%），1,129 条目，约 31,956 token**
- 索引之后还有 17,742 字符（12.2%）的 MEMORY / USER PROFILE

改一条技能描述 3 个字符的代价：

| 改动位置 | 需重发字节 | 占 prompt | 估 token |
|---|---|---|---|
| 第一条 | 133,964 | **92.3%** | ~38,558 |
| 25% 处 | 103,827 | 71.5% | ~30,161 |
| 一半处 | 74,160 | 51.1% | ~22,143 |
| 最后一条 | 18,718 | 12.9% | ~6,923 |

**已发生的真实漂移**：最近 200 个 prompt 里出现 **53 个不同的技能索引状态**；
全量 8,125 个 session 里有 **127 个不同索引状态**。
多数 session 的首字节分歧点落在 **~110,954（76.7%）**——正好是索引中段，
即「技能列表改动 → 其后 23% 的 prompt 全部重发」。

> **因果诚实边界**：把 session 按「本机是否首次出现该索引状态」分成 NOVEL / REUSED 两组，
> cron 的 cache-read 占比中位数分别是 0.709 / 0.806——方向符合预期但**差距小且有混淆**
> （NOVEL 组恰好也是输入最长的组：input/call 中位 4,189 vs 360）。
> 所以「索引改动造成 cache miss」在本机**是机制上成立、实测上未分离出独立效应**。
> 索引占 prompt 80% 这个事实本身是硬的；「改索引导致多少额外支出」是推断，不是实测数字。

### 3. 缺口：miss ledger 不落盘

Hermes 已经算出了一份很细的每轮缓存未命中账本
（`agent/prompt_cache_lifecycle/miss.py`）：
`cause`（expected/likely/possible/unknown）+ `confidence` + `diverged_at`（分歧在哪个部件）+ 读写 token。

但它只活在**进程内**：`miss.py` 的 `_BY_SESSION: OrderedDict`，上限 512 条，
**state.db 里没有任何表存它**。实测：全部 43 张表里唯一沾 "cache" 的是 `session_admissions`，
没有任何列存 miss 报告。

结果：**「上周那次缓存为什么没命中」在本机无法回答**——会话结束就没了。
这正是 Frames §6 说的缺口（"a cache Bill and per-thread X-ray that surface avoidable
rewrites rather than hit rate"）。

## 可落地结论

1. **度量先于优化**：先跑 `prompt_cache_geometry_audit.py` 拿到本机的 write/read/input/output
   分解。命中率高但 write 占比高 → 几何问题，不是 TTL 问题。
2. **改技能的代价要按位置算**：改索引靠前的条目 = 重发 ~92% 的 prompt。
   若要频繁改技能描述，把改动集中到索引**靠后**的条目，或接受一次全量重写。
3. **把索引从"提示词头部"移到"尾部"是最直接的降本杠杆**（TokenPilot 的 Ingestion-Aware
   Compaction 就是把 volatile 字段用稳定占位符替换 + 工具定义下移）。
   Hermes 现在的三层 tier 已经把技能索引放在 volatile 段（`system_prompt.py` 第 899 行），
   但 volatile 段在**索引之前**仍有 7.6% 的稳定内容，且 MEMORY/USER PROFILE 在索引**之后**——
   这个顺序本身是对的（volatile 在前、volatile 之后的内容会被一起重发）。
   **真正的杠杆是缩小索引本身**（渐进披露的下一层：只渲染 top-N 相关条目）。
4. **别把 compaction 当省钱手段**：TokenPilot 的核心警告是——
   文本裁剪/压缩改动了输入边界，会打碎 prefix continuity，**prefill 惩罚会盖过省下的钱**。
   先清 tool output（TRC）再摘要，不要早期压缩。
5. **落盘 miss ledger** 是本机最值得做的一件事（若要动 Hermes 源码）：
   `MissLedger.payload()` 已经是纯字典，直接写进 state.db 一张新表即可，
   就能回答"哪一天、哪个 job、因为什么原因（expected/likely/possible/unknown）缓存没命中"。
6. **canonicalization 的收益比想象中小**：IBM 的实测里，跨请求"等价但拼写不同"的内容很少，
   canonicalization 只把 prefill 降到 1.03–1.16×。**先查自己是不是真的有重写问题**，
   别一上来就写 schema 规范化中间件。

## 什么时候别用这个技能

- 只是要压 token 数 → 用 `agent-context-compression-policy`（压什么/何时压/省不省钱）
- 只是要算钱怎么摊到租户/任务 → 用 `agent-finops`
- 要推理层 KV 淘汰 → 用 `kv-cache-compaction-2026`
- Hermes 的 prompt 组装源码是 `agent/system_prompt.py`（三层 tier：stable/context/volatile）
  + `agent/prompt_caching.py`（4 个 cache_control 断点）
  + `agent/prompt_cache_scope.py`（rotation-stable cache scope）
  + `agent/prompt_cache_lifecycle/`（miss 账本、divergence 探测、TTL 经济学）

## 来源

- https://arxiv.org/html/2612.25352v2 — Frames（prompt cache 作为第三类 agent context）
- https://arxiv.org/pdf/2612.11419v1 — Residency Is Not Enough（IBM Research：19 个 harness 的默认上下文管理实测）
- https://arxiv.org/html/2612.19499 — PORTAL（visibility 控制原语解耦 prefix cache 与上下文管理）
- https://aclanthology.org/2026.findings-emnlp.899.pdf — TokenPilot（EMNLP 2026 Findings）
- https://agentnativeengineering.com/field-notes/2026-06-09-every-agent-feature-is-a-cache-invalidation-surface/
  — 「每个 agent 特性都是缓存失效面」（OpenClacky 7 条决策，命中率 ~90.6%）

## 本技能脚本

```bash
# 只读审计：支出分解 + 前缀几何 + 索引漂移 + ledger 落盘状态
python3 ~/.hermes/skills/research/agent-prompt-cache-geometry-2026/scripts/prompt_cache_geometry_audit.py

# JSON 输出（便于接 cron / 其他分析）
python3 ~/.hermes/skills/research/agent-prompt-cache-geometry-2026/scripts/prompt_cache_geometry_audit.py --json

# 反例验证：审计器必须能报出「坏布局」，否则它永远发现不了自己的 bug
python3 ~/.hermes/skills/research/agent-prompt-cache-geometry-2026/scripts/negative_control_test.py
```

审计器读 `~/.hermes/state.db`（`mode=ro`），**不写任何东西**，不发任何 provider 请求。
它读三处：`sessions`（cache_read/write/input/output tokens）、
`system_prompts`（真实发过的 prompt 全文）、表结构（ledger 是否落盘）。
