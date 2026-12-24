---
name: agent-memory-supersession-2026
description: Use when agent memory holds conflicting or stale facts. Memory validity vs visibility, deterministic supersession, conflict audit script.
trigger: 记忆冲突 / 记忆过期 / 事实矛盾 / 主模型冲突 / memory conflict / stale memory / supersession / 记忆失效 / 陈旧事实
version: "1.0"
author: saber
tags: [agent-memory, consistency, supersession, conflict-resolution]
related_skills: [agent-memory-hierarchical-2026, memory-progressive-disclosure, mem0-integration, agentmemory, memsyco-memory-calibration]
---

# Agent 记忆冲突与取代（Memory Conflict / Supersession）

## When to Use

- 长期记忆里同一个 key 出现**两个互相矛盾的值**，不知道该信哪个
- 记忆条目**没有失效标记**，改过的东西和没改过的一起进 prompt
- 要判断某个事实是"**过期了**"还是"**被取代了**"（两者处理方式不同）
- 跨多个记忆库（MEMORY.md / USER.md / 外部 provider）之间**对不上**
- 要做记忆**审计**：找出哪些条目已经没有现实依据了

## When NOT to Use

- 检索召回不准 / 召回不到 → 那是检索问题，看 `memreranker-reasoning-2026`、`agent-retrieval-utility-audit-2026`
- 记忆被投毒 → 看 `memory-poisoning-repair-2026`
- 上下文塞不下要压缩 → 看 `agent-context-compression-policy-2026`、`kv-cache-compaction-2026`
- 只是想**写**记忆条目，不涉及冲突 → 看 `memory-progressive-disclosure`

---

## 一、核心论点：冲突解决瓶颈在「装配」不在「存储」

2026 年一批独立工作得出同一个结论：**决定"哪个值是对的"这一步不该交给 LLM 判断，而该交给确定性代码**。

`Don't Ask the LLM to Track Freshness`（arXiv:2606.01435）在 MemoryAgentBench 的 FactConsolidation 任务上实测 22 个已发布记忆系统，
任务规则明明白白写在 prompt 里（"新事实序号更大"），结果**没有一个系统做对**：

| 系统 | FC-SH 单跳冲突解决 |
|---|---|
| HippoRAG-v2（最强已发布 RAG） | 54.0% |
| GPT-4o 长上下文（262K，直接看全量） | 60.0% |
| BM25（prompt 里已含新旧规则） | 48.0% |
| MemGPT / Cognee | 28.0% |
| Mem0 / Contriever | 18.0% |
| RAPTOR / GraphRAG / MIRIX | 14.0% |
| **Zep / Graphiti**（专门为 agent 记忆设计的时间知识图谱） | **7.0%** |
| 全部 22 个系统的多跳变体 | **≤ 7%（基本无解）** |

把流水线从「LLM 判断 + 直接回答」换成「**结构化候选抽取 + Python `max(serial)`**」，
**同骨干、同检索、同分块、同 TOP_K、n=100/格** 的匹配对比：

| 流水线 | 6K | 32K | 64K | 262K | 平均 |
|---|---|---|---|---|---|
| BM25 + LLM 判断（MAB 官方 prompt） | 63 | 70 | 75 | 61 | 67.2 |
| BM25 + 抽候选 + Python `max(serial)` | 71 | 78 | 81 | 82 | **78.0** |
| Δ | +8 | +8 | +6 | **+21** | **+10.8pp** |

换成 gpt-4o 骨干：**94.8%**（FC-SH），多跳 CAR 流水线 **51.5%**（vs 已发布最好 7%，+20pp 以上）。
匹配 262K 条件下，gpt-4o-mini 这条朴素流水线比最强已发布系统高 **+28pp**，比最弱的 Zep 高 **+75pp**。

### 两个可复现的失效机制

1. **先验覆盖（prior-override）**：主体是训练数据里有强先验的真实实体时（"芬兰的国球是冰球"），
   即使 prompt 明说"序号大者为准"，模型仍输出先验。**结构化抽取把实体文本从新鲜度判断步骤里摘掉了**——先验无从施加。
2. **序号漂移（serial-comparison drift）**：候选池随上下文变长而变大，模型跟不住哪个序号最大。
   表现为 64K 时 75% → 262K 时 61%，**掉了 14 个点**。
   论文做了排除性检查：两条流水线用的是**同一个 top-10**，且在"反事实事实确实被检索到"的题上，
   baseline 准确率仍从 78% 掉到 66%——**即使把正确答案亲手递给它，它也会用错**。

> **可迁移结论**：LLM 只该做**候选抽取**（它擅长），最终挑选必须是**确定性代码**（`max()` 精确、免费、可复现）。

### 边界：这个结论有明确的适用域

- 只对「**当前值**冲突」成立。对 Yes/No 题、历史题（"previous"）、聚合题，`max()` 是**错误的算子**，
  必须按题型组合处理。LongMemEval knowledge-update 上确定性流水线总体只**打平** LLM 判断（57.8% vs 64.4%，n=45）。
- 前提是**数据带显式版本标记**（序号、时间戳、日期）。没有版本标记就无从 `max()`。
- 论文自己承认这是**流水线级**效果（resolver + prompt + 输出格式 + temperature 同时变），不是隔离出的 resolver 贡献。
- 两条流水线**互补而非包含**：21% 的题只有 `max(serial)` 对，10.5% 的题只有 LLM 判断对。
  **只报平均分会掩盖这个事实**——必须报配对混淆矩阵。

---

## 二、validity ≠ visibility：两个正交维度，四状态 FSM

`Validity Is Not Visibility`（EMNLP 2026，MEMFSM，aclanthology 2026.emnlp-main.260）指出了一个更根本的结构性问题：

> **validity（这个事实还成立吗？）是事实的属性；visibility（这次查询该把它露出来吗？）是「事实×查询」对的属性。**
> 二者正交：一条事实可以「仍然成立但与当前查询无关」，也可以「在当下已失效但对历史查询有用」。

### 两个独立的失效维度

- **V_event**：事件触发的**取代**（supersedure）——「同 (subject, relation) 被新值覆盖」
- **V_time**：时间触发的**过期**（expiry）——「截止时间已过」

两者交叉出恰好四个状态：

| 状态 | V_event | V_time | 含义 |
|---|---|---|---|
| **ACTIVE** | 1 | 1 | 还成立、也没过期 |
| **SUPERSEDED** | 0 | 1 | 被新事实取代，**历史上仍然有效** |
| **EXPIRED** | 1 | 0 | 时间窗过期，对任何查询都是噪声 |
| **ARCHIVED** | 0 | 0 | 既被取代又已过期 |

### 关键性质：两者不可压成一个标量

命题 1（Proposition 1）：**不存在**任何单调标量 validity 分数 + 阈值路由，
能同时实现「当前查询只看 ACTIVE」和「历史查询看 ACTIVE+SUPERSEDED+ARCHIVED」。

证明思路：这类路由产生的可见集必然在偏序下**上闭**。
`V_CURRENT={A}` 是上闭的；`V_HISTORICAL={A,S,R}` **不是**——因为 `E ⊐ R` 但 `E ∉ V_HISTORICAL`。
两个要求无法同时满足。

推论 1（Corollary 1）：**两个二进制维度是充分且必要的（维度最小）**。

> **这就是为什么「给记忆打个时效分，按分过滤」注定失败**：
> 被取代的事实和已过期的事实在任何阈值下都落在同一侧，
> 但历史查询要前者、当前查询要后者。**必须保留两个维度，或者改用查询条件路由。**

### 路由表

| 查询意图 | 可见状态 |
|---|---|
| CURRENT（"我现在是什么/在哪"） | `{ACTIVE}` |
| HISTORICAL（"我以前是什么/在哪"） | `{ACTIVE, SUPERSEDED, ARCHIVED}`，**不含 EXPIRED** |

### 论文实测的现有系统落点

| 系统 | validity | intent-aware 可见性 | 保留历史 |
|---|---|---|---|
| Generative Agents / MemGPT / Mem0 / CoALA / A-MEM | ✗ 无 | ✗ | ✓（但陈旧，不区分新旧） |
| MemoryBank（Ebbinghaus 衰减） | 标量衰减 | ✗ | ✗ |
| RecallM（后写覆盖前写） | 仅事件 | ✗ | ✗（旧的直接没了） |
| Graphiti / Zep（每条边带时间区间） | 仅时间 | ✗ | ✓ |
| **MEMFSM** | **事件+时间** | **✓** | **✓** |

Graphiti 的实测数字说明了"只有 validity 没有 visibility"的后果：
**CURRENT 查询只有 31.2%，HISTORICAL 查询 95.0%**——
它保留得对，但**分不清现在该给哪一条**。
MemoryBank 的统一指数衰减在 24 组配置下**至少遗忘 90.7% 的记忆**。

---

## 三、架构层面：append-only 存储必然积累矛盾

`Governed Shared Memory`（arXiv:2606.24535，MemClaw/ArgusFleet）从**生产系统**角度给出四个失效类：

| 失效类 | 含义 | 典型场景 |
|---|---|---|
| **Unauthorized Leakage** | 越权检索 | 客服 agent 取到只给财务看的账务备注 |
| **Stale Propagation** | 更新没同步 | A agent 改了地址，B agent 还在取旧值 |
| **Contradiction Persistence** | 矛盾共存 | 两条互斥的用户偏好同时可检索 |
| **Provenance Collapse** | 来源丢失 | 取到一条事实却不知道谁写的、什么时候写的 |

其中 Contradiction Persistence 的根因写得很直白：

> **"Append-only 检索系统常常缺乏显式的取代语义，导致过期或矛盾的记忆无限期共存。"**

### 它的实测结果（真实生产服务）

- **取代正确率：条件性 90/90 = 1.000**——**当两条矛盾写入都被接纳时**，取代关系 100% 正确建立
  （post-commit 回读，新行带 `supersedes_id` 指向旧行，旧行翻成 outdated，约 6 秒内完成）
- 但**总体 detection_rate 只有 0.490**。差距**全部来自写入接纳环节**，不是检测器失败：
  **206/400 次写入被同步去重门以 409 拒掉**，冲突事实根本没进检测器。
- **stale_read_rate = 0/200**（没有哪个事实run同时返回两条活跃行）
- 写延迟 p50 1840ms / p95 4861ms——取代检测是**提交后异步**的，不增加同步写延迟

### 两个架构级教训

1. **同步去重门可能抢在异步矛盾检测之前**——流水线顺序本身就是 bug 源。
   「X is A」和「X is B」在文本上高度相似，会被近似去重当成重复写入直接拒掉。
   → **同步准入门必须放行语义冲突的写入**，否则取代永远建立不起来。
2. **权限强制可能是不对称的**：实测中租户隔离在 GET 和 search 两条路径都强制了，
   但**子租户（fleet/agent）级只在 search 路径强制**；GET-by-id 直接把行返给任何租户内调用方，
   **即使调用方带的是 agent-scoped 凭证**——身份被解析出来然后被 handler 丢掉了。
   → **每条检索路径都必须求值完整的 scope 谓词**，不能只在一条路径上做。

### 记忆写入的完整形式

```
w_i = (a_i, c_i, s_i, t_i, p_i)
        写者  内容  可见范围  时序   来源
```
**写入不是不可变的对话产物，而是状态转移**——后来的写入可以取代、失效、限制或反驳先前的记忆。
因此**检索必须同时纳入治理语义和时序语义**，而不只是语义相关性。

---

## 四、写时提交 + 保留被取代值（Memory of Memory / P-Mem）

`Memory of Memory`（arXiv:2609.25054）指出了两种现有做法的缺陷：

- **纯查询时重建**（大多数系统）：过时值会重新进入，同一个冲突被反复重新审判。
- **写时覆盖**（Mem0/Letta 的 LLM rewrite）：一次错误更新就**不可恢复**，旧状态丢失。

它要的组合是 **"arrival 时提交 + 保留被位移的值"**：

- **active frontier**：每个 resolved key 只暴露**一个当前值**
- 每个被位移的值**带来源保留**，成为 provenance 而非垃圾
- **类型化操作**决定新观察与既有值的关系：
  `accept`（取代在位者）/ `contest`（记录未决替代）/ `reject`（在位者错了）/
  `revoke`（吊销）/ `resolve`（了结悬案）/ `attach support`（只加支持，值不变）
- **保留模式**让一次错误提交仍可回滚

同源的 `Engram`（arXiv:2606.09900）实现是 **"invalidating, never deleting"**：
被矛盾的事实被打上 supersedes 链和完整来源，**永不覆写**，且常见情形**不调 LLM**。
`TEPA`（arXiv:2608.07429）把它叫做 **revocable evidence-memory**——
被新证据反驳的旧证据**从检索集里撤出**，但**保留下来供审计和日后重新启用**。

> **通用形态**：**在位者只有一个，被取代的永不删除但不再默认可见。**
> 这既满足当前查询，又满足历史查询与审计需求——正是 MEMFSM 四状态 FSM 的工程化。

---

## 五、本机实测：Hermes 的记忆存储是「无 validity 轴的平面表」

### 存储格式（真实代码）

`hermes-agent/tools/memory_tool_store.py`：

```python
ENTRY_DELIMITER = "\n§\n"
```

**MEMORY.md / USER.md 就是一张用 `§` 分隔的平面条目表**。
写 API 是 `add / replace / patch / remove`。**没有 validity 字段、没有取代指针、没有冲突检测。**
新条目与旧条目矛盾时只是并排躺着，**两条都永远活在 system prompt 里**。

按 `Governed Shared Memory` 的定义，这正是 Contradiction Persistence 的教科书形态。

### 审计脚本（本技能交付物）

```
scripts/memory_conflict_audit.py     # 审计器
scripts/test_memory_conflict_audit.py # 15 个反例用例
scripts/verify_ground_truth.json      # 地面实况核对表
```

```bash
# 审计真实记忆库
python3 scripts/memory_conflict_audit.py \
  "MEMORY.md=$HOME/.hermes/memories/MEMORY.md" \
  "USER.md=$HOME/.hermes/memories/USER.md" \
  --verify scripts/verify_ground_truth.json --today 2026-12-24

# 跑反例用例（验收必须）
python3 scripts/test_memory_conflict_audit.py
```

**审计器从不调用 LLM。** 所有 CONFIRMED 结论都由精确字符串/标签匹配得出，可复现、可审计。
启发式结论一律标 CANDIDATE，**不会被自动处置**。

| 检查 | 代码 | 级别 |
|---|---|---|
| C1 | `VALIDITY_AXIS_MISSING` — 库里没有任何有效性/取代标记 | CONFIRMED |
| C2 | `CONTRADICTION_SAME_STORE` — 同一库内同 key 不同值 | CONFIRMED |
| C3 | `CONTRADICTION_CROSS_STORE` — 跨库同 key 不同值 | CONFIRMED |
| C4 | `SUPERSESSION_CANDIDATE` — CURRENT/HISTORICAL 分裂但无取代链接 | CANDIDATE |
| C5 | `INVALIDATION_ORPHAN` — 声明某物已死但没记录替代者 | CANDIDATE |
| C6 | `STALE_DATED` — 条目内最新日期超过阈值 | CANDIDATE |
| C7 | `STALE_CONFIRMED` — 地面实况与库里断言不一致 | CONFIRMED |
| C2 | `CATEGORY_LABEL_REUSED` — 同标签挂了 ≥3 个不同值（是分类标签不是槽位） | CANDIDATE |

**退出码**：0=无 CONFIRMED，1=有 CONFIRMED，2=输入错误/空库（**fail-open**）。

### MEMFSM 意图规则（关键设计）

**CURRENT 断言与 HISTORICAL 断言不是矛盾**——那是"值被更新"的合法形态。
把它们报成矛盾，正是 MEMFSM 命题 1 警告的**单标量错误**。
所以审计器把它们单列为 `SUPERSESSION_CANDIDATE`，不并入矛盾计数。

### 本机 2026-12-24 实测结果

**审计前：**
```
status: GAP
entries: 54 (MEMORY.md 34 / USER.md 20)   claims: 56
governance: validity_axis_present=false  contradictions=1  stale_confirmed=1
            supersession_candidates=0  invalidation_orphans=4  stale_dated=9
```

**4 条 CONFIRMED（全部经地面实况核对，非猜测）：**

| # | 结论 | 实况证据 |
|---|---|---|
| 1 | `VALIDITY_AXIS_MISSING` (MEMORY.md) | 34 条目无任何有效性标记，全部隐式永久 ACTIVE |
| 2 | `VALIDITY_AXIS_MISSING` (USER.md) | 20 条目同上 |
| 3 | `CONTRADICTION_CROSS_STORE` (key=主模型) | **MEMORY.md 写「主模型=MiniMax-M3.1-Flash，备模型=DeepSeek-Flash」；USER.md 写「主模型=minimax-m3，备用模型=minimax/MiniMax-M2.7」。config.yaml 实际是 `MiniMax-M3.1-Flash`。两条同时进 prompt。** |
| 4 | `STALE_CONFIRMED` (key=hermes_version) | **库写「当前 v1.0.7（2026-12-19 实测）」；实测 `git describe --tags` = **v1.1.0**，commit 064c0c9df2。已升级 5 天，记忆里还是旧版本号。** |

CANDIDATE 另有 9 条 `STALE_DATED`（最老的 2026-09-07，108 天）、4 条 `INVALIDATION_ORPHAN`、
1 条 `CATEGORY_LABEL_REUSED`（USER.md 的「用户偏好：」被复用于 ≥8 个不同事实——是分类标签，不是槽位）。

**按本技能第六节的铁律修正后（原地改 MEMORY.md / USER.md）：**
```
status: PARTIAL
entries: 55 (MEMORY.md 35 / USER.md 20)   claims: 57
governance: validity_axis_present=true   contradictions=0  stale_confirmed=0
            supersession_candidates=0    invalidation_orphans=0  stale_dated=9
```
**CONFIRMED 归零。** 修法正是技能自己写的规则：
- 版本条目改成「**当前 v1.1.0**」+ 单独一条「历史 v1.0.7（已被 v1.1.0 supersede）」→ 补上 validity 轴
- 两个库的「主模型」条目统一成实测值 → 消除跨库矛盾

> 剩下的 9 条 `STALE_DATED` 是**复核触发器，不是缺陷**：条目带日期但没有任何实测来证明它过期了
> （比如「用户QQ号」这类稳定事实也带日期）。它们只提示「该看一眼」，不是「一定错了」。
> **CANDIDATE 永远不应该被自动处置**——自动删条目比留着一个陈旧条目更危险。

---

## 六、写记忆的铁律（本技能的可操作部分）

### 1. 每个易变事实必须带「当前/历史」标记 + 日期

```markdown
Hermes版本：**当前 v1.1.0**（2026-12-24 实测 commit 064c0c9df2）。
Hermes版本：历史 v1.0.7（2026-12-19 实测），已被 v1.1.0 取代。
```

**没有取代链接的「当前/历史」对 = 历史值对当前查询不可达**（审计器报 `SUPERSESSION_CANDIDATE`）。

### 2. 取代是「标记」不是「删除」

被取代的值**留在库里并打上取代链接**，这样：
- 当前查询 → 只看 ACTIVE
- 历史查询 → 也能取到
- 审计 → 能追出"这个值什么时候被谁改掉的"

**删除会同时摧毁这三个能力。** `Memory of Memory` 的原话：**在位者只有一个，被取代的永不删除但不再默认可见。**

### 3. 同一个 key 在不同记忆库里必须一致

MEMORY.md 和 USER.md 同时进 prompt。**同一个 key（主模型、账号号、路径）在两库里出现不同值，
就是矛盾，而且模型会随机挑一个信。**
→ **审计器的 C3 就是为这条存在的。**

### 4. 分类标签 ≠ 槽位

「用户偏好：」这种标签下面挂几十条不同事实，是**合法的分类**。
「主模型：」下面是**一个槽位**，只能有一个值。

> 审计器用「同 key 下不同值 ≥3 个」判定分类标签，把这类从矛盾中排除。
> 早先版本没做这个区分，在本机真实库上误报了 3 条矛盾——**这是本轮实测抓到的真 bug**。

### 5. 事实改了就当场改，别攒着

记忆的失败模式是**沉默**的：条目不会报错，只是慢慢变得不对。
`SKALE` 系列工作整篇在讲同一件事——**agent 不知道自己的记忆什么时候不再有效**。

→ **改配置 / 升级 / 删项目后，立刻同步对应记忆条目**，并跑一次审计器。

### 6. 定期审计

```bash
python3 scripts/memory_conflict_audit.py \
  "MEMORY.md=$HOME/.hermes/memories/MEMORY.md" \
  "USER.md=$HOME/.hermes/memories/USER.md" \
  --verify scripts/verify_ground_truth.json
```

`--verify` 指向一张**地面实况表**（`{key: {needle, current}}`）——
用实测值（`git describe --tags`、`config.yaml`、文件存在性）去核对库里的断言。
**没有地面实况的审计只能报启发式，不能报 CONFIRMED。**

---

## 七、这套方法与既有技能的分工

| 技能 | 管的是哪一层 | 与本技能的边界 |
|---|---|---|
| `agent-memory-hierarchical-2026` | 分层存储（短/中/长期） | 本技能管**同层内的事实一致性**，不管分几层 |
| `memory-progressive-disclosure` | 记忆怎么组织、怎么省 token | 本技能管**内容对不对**，不管怎么排版 |
| `mem0-integration` / `agentmemory` / `memu` | 外部记忆引擎接入 | 本技能是**跨引擎通用的判据**，也能审计外部引擎 |
| `memsyco-memory-calibration` | 记忆该不该用（谄妄） | 本技能管**值之间冲突**，它管**该不该引用** |
| `memory-poisoning-repair-2026` | 记忆被恶意写入 | 本技能管** innocently 过期/矛盾**；被投毒是另一条轴 |
| `agent-context-compression-policy-2026` | 上下文压缩省不省钱 | 本技能管**压缩之前内容对不对**——**压错的内容省再多钱也是错的** |

**共同点**：这几篇论文和本机实测指向同一句话——
**记忆系统的瓶颈不在"存了多少"，在"当前存的是不是真的"。**

---

## 八、反例验收（脚本类交付物必跑）

审计器这类东西**跑真实安装永远发现不了自己的 bug**。本轮反例用例抓到的**真实 bug**：

1. **裸子串 `"ACTIVE"` 匹配到了无关词里的 ACTIVE** → MEMORY.md 假通过 C1。
   修法：ASCII 标记走**词边界**正则。
2. **裸子串 `"无"` 匹配到了「无法升级」里的无** → **静默吞掉了一条真的过期版本告警**。
   修法：中文「无」必须**独立成词**才算缺失线索。
3. **`用户偏好：` 被当成单一槽位** → 真实库上**误报 3 条矛盾**。
   修法：同 key 不同值 ≥3 个 → 判为分类标签，单列 `CATEGORY_LABEL_REUSED`。
4. **日期标注的标签与无日期标签被当成不同 key** → 漏报矛盾。
   修法：规范化 key 时剥掉括号注释。
5. **C5 的「有替代者」判定过宽**（把无关正文里的「改为/现为」当替代记录）→ 漏报孤儿。
   修法：只认**取代链接标记**。
6. **C7 地面实况 key 是 ASCII snake_case，库里是中文** → 核对**从未触发**，
   这是校验器最坏的失效方式（静默不工作）。修法：前缀回退匹配。

> **通用教训**：**校验器静默不工作，比校验器报错更危险。**
> 每个反例都要断言"该报的报了"，也要断言"不该报的没报"。
> 只跑真实安装的探测器，**永远发现不了自己的 bug**。

---

## 来源

- https://arxiv.org/html/2606.01435v1 — Don't Ask the LLM to Track Freshness (确定性聚合 vs LLM 判断)
- https://aclanthology.org/2026.emnlp-main.260.pdf — Validity Is Not Visibility (MEMFSM/VALIDMEM, EMNLP 2026)
- https://arxiv.org/html/2606.24535 — Governed Shared Memory (MemClaw/ArgusFleet, 4 失效类 + 取代实测)
- https://arxiv.org/html/2609.25054v1 — Memory of Memory (P-Mem, 写时提交 + 保留被取代值)
- https://arxiv.org/html/2606.09900v1 — Engram (bi-temporal, invalidating never deleting)
- https://arxiv.org/html/2608.07429 — TEPA (revocable evidence-memory)
- https://arxiv.org/html/2605.26252 — Is Agent Memory a Database? (修订/冲突/遗忘四失效模式)
- https://arxiv.org/pdf/2611.19752 — StaleBench (现有系统各自处理取代的方式互不兼容)
- https://arxiv.org/html/2604.11364 — The Missing Knowledge Layer (四层分解 + BEAM 矛盾解决 <0.05)
- https://proceedings.iclr.cc/paper_files/paper/2026/file/fd1eff9dd295df50a41f2521942fa31d-Paper-Conference.pdf — MemoryAgentBench (FactConsolidation)
- 本机代码：`~/.hermes/hermes-agent/tools/memory_tool_store.py`（ENTRY_DELIMITER / add-replace-patch-remove）
