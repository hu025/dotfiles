---
name: agent-retention-economics-2026
description: Use when retention/pruning/cleanup/storage growth of agent state, traces or checkpoints is being sized, audited, or questioned. Reference-counted reclaim math, head-vs-tail sampling miss probabilities, and the vacuum/row-deletion ordering trap.
version: "1.0"
author: saber
tags: [agent-ops, retention, storage, observability, sampling, sqlite]
related_skills: [hermes-ops-playbook, devops, agent-fault-detection-otel]
---

# Agent Retention Economics

## When to Use

- 要估算「删掉旧数据能省多少」时（state.db / checkpoint store / trace store）
- 要决定 head sampling（先抽）还是 tail sampling（后抽）时
- 有人主张「跑个 VACUUM 就能省空间」时
- 审计 agent 观测/追踪的保留策略、采样率、留存窗口时
- 磁盘增长但「prune 开着啊」时

## When NOT to Use

- 只是要**执行**一次 prune（那是 `hermes sessions optimize-storage` / `hermes checkpoints prune` 的事）
- 要设计**观测信号本身**（span 模型 / 故障检测）——那是 `research/agent-fault-detection-otel`
- 要控制**上下文 token**（那是 `research/agent-context-compression-policy`，与存储成本正交）

---

## 核心判断（一句话）

> **保留策略是「证据分配问题」，不是「存储压缩问题」。**
> 而在 agent 存储里，**「多少比例的行是旧的」不等于「能回收多少比例的字节」**——
> 因为载荷是**共享**的，必须**引用计数**。

---

## 一、最容易错的一个数：行数占比 ≠ 字节回收率

**本机实测（2027-01-02，`~/.hermes/state.db`）**：

| 量 | 值 |
|---|---|
| `system_prompts` 表 | 180.0 MB / 2286 行 = **state.db 的 28.7%** |
| 单条最大 prompt | 173,994 字节 |
| session 总数 | 9015 |
| >90 天的 session | 8577 = **95.1%** |
| **朴素估算**（95.1% 的行是旧的 → 95.1% 的 prompt 字节可回收） | 170.8 MB |
| **引用计数真值** | **150.3 MB / 1971 条（83.5%）** |
| 被 >1 个 session 引用的 prompt | 1441 / 2294 = **62.8%** |
| 单个 prompt 最多被引用 | **149 次** |

**为什么差 11.6 个百分点**：prompt 是**内容寻址**的（`hash=sha256(prompt 文本)`），
同一个 prompt 文本被 149 个不同 session 复用。只有当**每一个**引用它的 session
都过保留期，这条 prompt 才真正可回收。

> **铁律：估算回收量必须按「引用它的所有 session 都在窗口外」来算，
> 不能按「session 行数占比」来算。**

本机审计器把这个差值做成了硬断言（C4）：朴素占比与引用计数真值
相差超过 10 个百分点就报 GAP。

### 铁律：查孤儿必须查**两条引用通道**

Hermes 把内容寻址的文本存在 `system_prompts`，引用它有两列：
- `sessions.system_prompt_hash`
- `sessions.tool_names`（工具列表的 pin）

**只查一列 → 假孤儿 52 条；两列都查 → 真实孤儿 0 条。**
审计器 C5 用两列的 UNION。若只查一列，会报出 52 个「孤儿」，看起来像「prune 没跑」，
其实是口径 bug —— **这是个会让人去修错东西的假阳性**。

---

## 二、VACUUM 不会凭空变出空间

**本机实测**：`PRAGMA freelist_count = 0`（0 字节 / 0.04%）。

> **VACUUM 只压缩「已经空出来的页」。**
> freelist 为 0 时，VACUUM 回收 ≈ 0。
> **必须先 DELETE 行，再 VACUUM。**
> 顺序反了 = 白跑一次（而且 VACUUM 要重写整个库，是最贵的一步）。

本机 `config.yaml` 的 `sessions.vacuum_after_prune: true` 顺序是对的。
但 `auto_prune: false` 让整条链**从来没被触发过**。

---

## 三、head sampling 的漏检概率（数学，不是直觉）

**mLSys Book ch.14 的核心等式**：head sampling 在执行结果未知时就决定保留。
一个发生了 n 次的失败模式，在采样率 p 下**完全没有任何详细记录**的概率：

```
P(zero traces) = (1 - p)^n
```

**本机实测代入**（cron 产物里 152 轮中 36 轮有真实异常标记，最常见失败模式 31 次）：

| head 采样率 p | P(这个模式一条记录都没有) |
|---|---|
| 2% | **53.5%** |
| 5% | 20.4% |
| 10% | 3.8% |
| 50% | 0.0% |

> **head sampling 按比例丢失败，不只是丢成功。**
> 罕见失败模式恰恰是 head sampling 最容易全军覆没的。

### 但 tail sampling 不是免费的

mLSys 的算例（每小时 10000 trial，1.4 MB/条）：

| 策略 | 24h 下游字节 | 保留的失败记录 |
|---|---|---|
| 全量保留 | 336 GB | 全部 |
| head sampling 5% | 16.8 GB | **期望** 20 条/小时（**不保证**） |
| tail sampling（保全部失败+未决+1%对照） | 23.2 GB | **保证** 400 条/小时 |

> **两个必须同时记住的结论**：
> 1. tail 比 head **多花** 38% 的字节，换来的是**保证**而不是**期望**。
> 2. **总量由「失败率 + 未决率」这个不可压缩的地板决定**，
>    可调的部分只是「成功样本的对照采样率」（每 1% 对照 = 每天 3.2 GB）。
>    → **降存储的杠杆在「成功样本的采样率」，不在失败样本上。**

### tail sampling 的两个前置条件（agent 场景特别容易踩）

1. **整个 run 必须缓冲到结束才能决定** → 成本从存储转移到**内存 + 延迟**。
   多 agent 场景必须**整棵树一起留或一起丢**（丢掉失败的那个子 agent，
   留下的父 agent 无法解释失败）。
2. **触发后采集不到前置证据**（flight recorder 存在的原因）：
   20 分钟前的一次 read 导致了可疑的 upload，事后加埋点只看得见 upload，看不见 read。
   → 需要**滚动 ring buffer**（Hubble 模式）。

---

## 四、证据组合（evidence portfolio）：单一采样规则必然失一项

eunomia.dev 的论点：保留策略要同时服务三个目的，**单一规则必然漏掉一个**：

| 目的 | 单一策略的失败 |
|---|---|
| ① 估计总体常态 | 只留异常 → 总体频率被高估（trigger-only 数据有偏） |
| ② 抓罕见高代价事件 | 只留代表性样本 → 1/1000000 的破坏性轨迹仍在 1/1000000 |
| ③ 跨步骤因果诊断 | 只留异常 → **没有对照**，无法区分「哪一步异常」和「哪一步本来就那样」 |

→ **必须保留一份已知的随机对照组**。孤立的一条失败记录不能区分因果。

**预算的形式化**：
```
π* = argmax_π E_{q~P(Q)}[ V_q(R_π(T)) ]   s.t.  E[C(R_π(T))] ≤ B
```
- `C` = 运行时开销 + 字节 + **隐私暴露** + 索引成本 + 人工/模型复核成本
- `V_q` = 保留的证据能否让人得出**正确结论**（不是事件计数高不高）
- `P(Q)` = **明天的故障类别是未知的** → 只按已知触发器花预算的策略，
  会变成「高效地重复发现已知问题，同时对新的完全失明」

> **→ 必须留一块探索预算（exploration reserve）**，即使当下什么都不像有问题。

---

## 五、留存分层：时钟从**脱敏之后**开始

| 层 | 内容 | 相对寿命 |
|---|---|---|
| Metadata | run ID、版本、outcome、duration、计数 | 最长 |
| Redacted trace | 完整 span 树，载荷已脱敏 | 中 |
| Raw payload | 未脱敏正文（如果还留的话） | 最短，或不留 |

**两条不可省的规则**：
1. **脱敏必须在存储之前做** → 留存时钟从已脱敏数据开始起算；
   否则删除请求要去原始数据里找，隐私暴露窗口比留存窗口长。
2. **成本/用量遥测不能采样**（changegamer）——「花费必须从每一次运行都算出来」。
   采样的只能是**重型诊断载荷**。
   → **评估分母必须完整**，不能采样。

mLSys 的对应表述：**accounting record 永不采样**，
它是唯一能算出总体失败率的东西（从 tail 采样出来的 trace 集合算总体率是有偏的）。

---

## 六、本机落地状态（2027-01-02 实测）

| 检查 | 状态 | 数字 |
|---|---|---|
| `sessions.auto_prune` | **false（未武装）** | retention_days=90 |
| `checkpoints.auto_prune` | **false（未武装）** | retention_days=7, max_snapshots=50 |
| `system_prompts` 载荷 | 180.0 MB = state.db 的 28.7% | 2286 行，最大单条 174 KB |
| >90 天 session | 8577 / 9015 = 95.1% | 引用计数后可回收 **150.3 MB** |
| 真实孤儿 prompt | **0**（两通道都查） | prune 虽未跑，但无孤儿残留 |
| state.db freelist | **0 字节（0.04%）** | VACUUM 单独跑 ≈ 回收 0 |
| checkpoint store | **419.9 MB / 60,401 文件** | 增长 **9.25 MB/天**（近 7 日） |
| 磁盘余量 | 10.5 GB | 按当前速率 ≈ 37 个月 |

### 已有的正确机制（不要重复造）

Hermes **自带**这套东西，只是没开：
- `session_retention.run_auto_prune_and_vacuum` —— 启动时自动 prune + VACUUM
- `_delete_unreferenced_system_prompts` —— 删掉无人引用的 prompt
- `hermes_cli/prune_advisor.py` —— 磁盘低时提示用户开 `sessions.auto_prune`
- `hermes_cli/doctor_state.py:409` —— **doctor 已经会报**
  「state.db is large — enable sessions.auto_prune in config.yaml」
- `agent/checkpoints/maintenance.py:auto_prune_from_config` —— checkpoint 自动 prune
- `hermes checkpoints prune` —— 手动（`--force` 确认）

> **发现路径的方法论**：写「本机没有 X」之前，
> **先去 grep X 的配置键**。`auto_prune` 这个键存在且被代码读取，
> 只是值为 false —— 结论应是「**机制在但没武装**」，
> 而不是「**机制不存在**」。这两句话导向完全不同的修复动作。

### 修复顺序（成本从低到高）

1. `sessions.auto_prune: true`（配置一处，先别动别的）
2. `checkpoints.auto_prune: true`
3. 再看 `hermes doctor` 的 state.db 那条警告是否消失
4. **只有在需要立刻回收空间时**才手动
   `hermes sessions optimize-storage`（**需要 gateway 停机**）
   或 `hermes checkpoints prune --force`

> **不要跳过第 4 步去做第 1 步之前的手动 prune**：
> 手动 prune 会删掉历史，而历史正是「失败率基线」和
> 「prompt 发布审计」（见 `research/agent-prompt-release-2026`）的证据源。

---

## 七、审计器

```bash
# 审计本机（只读，state.db 用 mode=ro 打开）
python3 ~/.hermes/skills/research/agent-retention-economics-2026/scripts/retention_economics_audit.py

# 机器可读
python3 .../retention_economics_audit.py --json

# 负控（构造反例 + 真实安装已知阳性 + 变异测试）
python3 .../retention_economics_audit_negative_test.py
```

### 7 条检查

| ID | 检查 | 抓什么 |
|---|---|---|
| C1 | `sessions.auto_prune` 是否武装 | 保留策略没开 |
| C2 | `checkpoints.auto_prune` 是否武装 | 快照对象永不回收 |
| C3 | prompt 载荷是否占主导 | 载荷集中在一个可回收点 |
| C4 | **回收估算是否引用计数** | 行数占比被当成字节回收率（**签名检查**） |
| C5 | 无孤儿 prompt（两通道） | prune 没跑 / 口径 bug |
| C6 | VACUUM 回收余量 | freelist=0 时误以为 VACUUM 能省空间 |
| C7 | 增长速率 vs 磁盘余量 | 增长失控 |

### 验收标准（2027-01-02 实测）

- 真实安装：**4 GAP / 0 WARN**，回收 150.3 MB / 1971 条 —— 与手工核算**完全一致**
- 负控：**17/17 PASS**
  - **LOGIC**（4 项）：构造 fixture 复现手工答案（3 条全旧 = 3 条/6000B；
    1 旧+1 新共享 = 只回收 1 条/2000B；tool_names-only 不是假孤儿；真孤儿必被检出）
  - **CHAIN**（4 项）：真实安装必须检出**已知阳性**
    （`auto_prune=false`、`auto_prune=false`、prompt 载荷 >150MB、回收 100–200MB）
  - **MUTATION**（5 项）：改数据 → 结果必须翻；改回去 → 必须翻回来
    （auto_prune 翻转、恢复翻转、session 变新 → 回收归零、加一个新引用者 → 回收归零）
  - **INVARIANT**（3 项）：不针对任何已知 bug 的通用不变量
    - INV-1 引用计数回收率 ≤ 朴素行数占比
    - INV-3 空输入不崩且报 0（不编造数字）
    - INV-4 每条 finding 都有非空 detail

---

## 八、通用教训（写审计器时反复验证）

### ★ 教训一：「0 发现」必须先自证「我读到了数据」

本轮第一版如果只查 `sessions.system_prompt_hash` 一列，
会报出 **52 个孤儿** → 看起来像「prune 从没跑过」→ 会去修一个不存在的 bug。
**两列 UNION 后是 0。**
→ 负控里**必须**有一条「已知阳性样本必须被检出」，
也**必须**有一条「已知阴性样本不得误报」。

### ★ 教训二：共享载荷让「行数」和「字节」脱钩

引用计数是本轮的核心。任何「删掉 X% 的行能省 Y% 的空间」的估算，
在载荷共享的系统里都不成立。
→ **引用计数不是可选的精确化，是前提条件。**

### ★ 教训三：机制存在 ≠ 机制生效

`auto_prune` 这个键存在、代码路径存在、doctor 甚至会提示，
但值是 `false` → 整条链从没跑过。
→ 审计「保护动作是否生效」要按「**故障/增长发生时保护是否真的执行了**」取证，
   不是看「机制存在」。**报告里要写清是「没开」还是「没有」。**

### ★ 教训四：先 grep 配置键，再断言能力缺失

本轮差点写成「Hermes 没有 prompt 保留机制」——错的。
真实情况是「有，没武装，且 doctor 已经在提示」。
这两句导向完全不同的动作：前者去写代码，后者改一行配置。

### ★ 教训五：审计「保留策略」要同时报两个量

**可回收量**（reference-counted）和**不可压缩地板**（失败率 + 未决率决定的部分）。
只报前者会让人以为「降采样率就能全解决」；
只报后者会让人以为「存储成本不可控」。

---

## 来源

- mLSys Book v3 ch.14（Agent Operations）—— 保留/采样/账本分离
  https://mlsysbook.ai/vol3/14_agent_operations/14_agent_operations.html
- eunomia.dev —— Agent Trace Evidence Budget（证据组合 / 组合公式）
  https://eunomia.dev/research/agent-trace-evidence-budget/
- ChangeGamer —— 采样与留存分层（脱敏先于留存时钟；成本遥测不采样）
  https://changegamer.ai/articles/sampling-and-retention-of-agent-traces.md
- Braintrust —— LLM trace storage（head vs tail、截断风险、计费模型）
  https://www.braintrust.dev/articles/llm-trace-storage
- getmaxim.ai —— LLM 遥测四阶段（采集/过滤/富化/路由；标签基数上限）
  https://www.getmaxim.ai/articles/observability-for-llm-traffic-collect-filter-enrich-route/
- vector-labs.ai —— The Telemetry Tax（观测支出占推理支出 10–20%）
  https://vector-labs.ai/insights/the-telemetry-tax-why-ai-observability-pipelines-are-quietly-draining-mlops-budgets
- 本机源码（已实测）：
  - `persistence/housekeeping/maintenance.py`（prune_sessions / prune_reclaim_estimate）
  - `persistence/sqlite/conversation/_store/prompt_refs.py`（两条引用通道）
  - `persistence/sqlite/conversation/_store/core.py`（`_delete_unreferenced_system_prompts`）
  - `hermes_cli/prune_advisor.py`（低磁盘提示）
  - `hermes_cli/doctor_state.py:409`（doctor 已报 state.db 过大）
  - `agent/checkpoints/maintenance.py`（`auto_prune_from_config`）
