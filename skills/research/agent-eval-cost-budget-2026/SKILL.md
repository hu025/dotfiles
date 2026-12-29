---
name: agent-eval-cost-budget-2026
description: "评估成本与采样预算层 — judge 查询预算分配/方差自适应采样/分层抽样/评测账单归因。触发词：LLM-as-judge 成本、judge 预算、评测采样率、评估账单归因、ensemble 集成打分成本、criteria 注入、batch 离线评估、判官抽样、eval budget、judge cost、采样预算、评估成本、评测开销。"
version: "1.0"
author: Luna
license: MIT
metadata:
  hermes:
    tags: [agent, evaluation, llm-as-judge, cost, budget, sampling, finops]
    related_skills: [agent-judge-agreement-metrics, agent-finops, agent-context-compression-policy,
                     agent-oracle-strength-2026, agent-capability-exposure-2026]
category: research
---

# 评估成本与采样预算层（2026）

## When to Use

- 要决定"**每个样本都打分**还是**按预算抽样打分**"时
- 要给 LLM-as-judge 调用**分配有限预算**（哪些样本多打几次、哪些一次就够）时
- 要把**评测开销与生产开销分线**记账时（现在本机做不到，见下方 GAP）
- 要判断"**换更便宜的 judge**"到底能省多少、值不值得时
- 要给 agent 轨迹（trajectory）做**低成本自动评估**时

**不适用**：judge 与人标的一致性统计（→ `agent-judge-agreement-metrics`）；
生产 token 成本归因与摊销（→ `agent-finops`）；上下文压缩省不省钱（→ `agent-context-compression-policy`）。

## 与既有技能的分工（边界）

| 技能 | 覆盖的层 |
|---|---|
| `agent-judge-agreement-metrics` | judge **准不准**（kappa/abstention/聚合层级） |
| `agent-finops` | 生产 token **怎么摊销到业务** |
| `agent-context-compression-policy` | agent loop 层上下文压缩**省不省钱** |
| **本技能** | **评测要花多少 / 花在哪 / 怎么花最少** |

## 核心结论（按可迁移价值排序）

### 1. judge 调用的方差是**异质的**——这才是预算分配的关键

同一份 rubric 打同一个样本，重复 k 次得到的分数**方差随样本差异极大**：
事实类问题 σ²≈0.0001（一次就够），主观类问题 σ²≈10（要打很多次）。

**可移植推论**：不要用统一 k 给所有样本打分。用**方差自适应分配**——
把预算集中投到"分数摇摆最大的"样本上。

- 论文：arXiv:2602.15481 *LLM-as-Judge on a Budget*（Saha/Wagde/Kveton, Adobe/UIC）
- 算法 **ROBIN**（已知方差）/ **ROBIN-HOOD**（未知方差，**可实现**）
  - ROBIN 贪心规则：每步拉 `argmax_i σ_i² / n_i(t-1)` —— 高方差优先 + 欠采样优先
  - ROBIN-HOOD：先均匀探索 t₀ 次估方差，再用方差上界 V̄_i(t) 替换 σ_i²
- 理论：WCE ~ Õ(√(Σσ_i²/B))；ROBIN-HOOD 因未知方差多付 **√6** 因子
- **本机独立复算（`scripts/verify_judge_budget_claims.py`）**：
  - 同预算下 adaptive 在 **8/8 行**优于 uniform（改进 15.8%–35.8%）
  - 按 1/√B 律换算的**等价预算**：平均省 **1.88×**、中位 **2.10×**（区间 1.35×–2.41×）
  - WCE 标度比 mean(50k/100k)=**1.388**，理论 1/√2=1.414 —— 吻合
  - ⚠️ 论文的"almost half the sample-complexity"是**聚合口径**：只有 **4/8 行**严格达到 2.0×，
    其余行在 1.35×–1.88×。**引用时不能写成逐行普适。**

### 2. 最省钱的两个动作是"注入准则"和"集成"，不是"换模型"

arXiv:2604.13717（RewardBench 2，1753 样本，跨 OpenAI/Anthropic）：

- **criteria 注入**（给 rubric 加一句任务专属判据）：+3.0pp，成本几乎为零（只多几个 input token）
- **ensemble k=8**（同一 rubric 独立采样 8 次取均值）：+9.8pp，成本 5.0×
- 两者叠加：**+11.9pp**（83.6%），成本 5.3×
- **mini + criteria k=8** 达 **85.8%**（+13.5pp 最高），成本仅 **1.3×**
  → **小模型 + 集成 + 准则 ≈ 大模型 + 集成的准确度，成本 1/4**
- ⚠️ **被证伪的省钱思路**（论文实测）：
  - calibration context（注入已打分样例做锚定）：k=1 时 +1~2pp，**k=8 时完全被集成吃掉**（±0.2pp 内）→ 别叠加
  - adaptive model escalation（按方差路由到大模型）：**作者自己结论是不推荐**
    - 硬路由有"死区"：部分响应升级不改四选一赢家
    - 软混合 test-set 80.2% **打不过** full k=8 的 81.5%（in-sample 83.2% 是**过拟合假象**）
    - 方差路由信号本身很弱：方差 vs 正确性 r=−0.13，AUC=0.60
- ⚠️ **temperature=0 不等于确定性**：k=1 时温度 0/0.3/0.7/1.0 准确率都在 71–73%（CI 重叠）；
  k=8 时温度 0 只给 +4.6pp，温度 1.0 给 +9.8pp —— **温度 0 仍需集成**（GPU 浮点非确定 + 无 seed）

### 3. 评测账单有**六条线**，只数前两条是最常见的错误

dev.to 2026-10-16 的成本模型（价格已核到 2026-10-16 挂牌价）：

1. 被测系统推理成本 2. 离线 judge 调用 3. 在线（生产流量）评判 4. 人工复核 5. 评测/可观测工具 6. 工程人力

- **人或工程成本占 76–98%**，token 只是小头（pilot 非人力 $404/mo / 人力 $4047/mo）
- 单次 judge 调用（2000 in + 300 out）：
  - small tier **$0.00035** / mid tier **$0.0070** / frontier **$0.0140**（batch 一律减半）
- 换 judge 档位是最大技术杠杆：企业场景 frontier→small 每月省约 **$28,700**
  ⚠️ 但前提是"small judge 与人标一致性足够"——**必须先在自己 golden set 上测 agreement 再换**
- 自建 judge 的盈亏平衡点：H100 全月 $2,913 ≈ 832k 次 mid-tier batch 调用
- **反复用同一份 rubric = 天然 prompt cache 候选**（Anthropic cache read 0.05–0.1× base input）

### 4. 三层叠加的降本结构（cascade → sampling → cache）

- **cascade**：便宜的判定器先跑（正则/本地分类器/开源 guard 模型 8B 级，单次比 frontier 便宜 100–1000×），
  只有"边界带"才交给 LLM judge
- **sampling**：质量类 rubric 只需 5–10% 确定性抽检；**按风险分层**采样
  （高危/高价值会话 100% 评判，其余低比例随机），而不是一个平铺采样率
- **cache**：精确匹配缓存的 key 必须包含**每一个 evaluator 输入 + 配置 + 检索到的上下文 + 版本标识**
  —— 缺一项就会错误命中
- 三层叠加：评测账单降 **80–95%**

### 5. 轨迹评估：单次 judge 调用 + 确定性预处理

arXiv:2610.03315 *LiteTrajEval*（生产 agent 平台已部署）：

- **架构**：离线生成领域规则档 → 在线预处理打启发式失败标记 → **固定全局预算内序列化** → **单次** rubric-guided judge
- 对比 AgentRx（多次调用）：失败定位对齐 **+20–35pp**（Magentic-One）、**至多 +23pp**（τ-retail），
  成本降 **6×**（同 judge 模型）/ **22×**（换 DeepSeek-v4-flash），评估时间降 **8.7×**（15,990s → 1,840s）
- 关键取舍：**固定预算内序列化优于粗暴截断** —— 粗暴截断会切断因果链
- 启发式信号还能**零 LLM 调用**工作：仅状态规则 → 检测率 56.8%（Magentic-One），
  但对齐率 45.6% —— **能"发现有问题"不等于能"定位到哪一步"**

### 6. 黑盒测试选择：省的不是 token，是**执行**

arXiv:2611.34617（Delft，10 个 agent benchmark）：

- 受限预算下的 agent 评测 = **测试用例选择**问题
- **Category Partition**（按任务类别分层）在 5/10 个 benchmark 上取得最低中位误差
  （SWE-bench Verified：执行 100 而非 500 任务，成本 $225 → $47，成功率估计误差仅 **0.8pp**）
- **LLM-as-judge 选择更适合"早期失败发现"**：同等预算下选中任务暴露失败的比例 **53.0% vs 随机 27.4%**
- ⚠️ **没有单一策略同时最优**：估计成功率用黑盒回归策略，发现早期失败用 judge 难度策略

### 7. 多 judge + 有代价：Neyman 分配的推广

arXiv:2605.23362（NeurIPS 2026, KAIST/KTH）：

- 形式化为 **budgeted heteroskedastic multi-judge estimation**：K 个样本 × J 个 judge，
  每个 judge 有**已知代价 c_j**、每个 (样本, judge) 对有**未知异方差 σ_{k,j}**
- **EST-IVWE**：强制探索 N₀ 次估方差 → 逆方差加权估计 → 最优分配
- 局部 minimax 下界匹配 oracle 速率 → **渐近 instance-optimal**（差 log 因子）
- 推广了 arXiv:2602.15481（后者只考虑 J=1 且 p=∞）
- 含义：**judge 越贵不一定越准**；应按 (样本, judge) 对的方差/代价比分配，
  而不是"固定用某个 judge 打全部"

## 本机实测 GAP（2026-12-29，`scripts/eval_cost_audit.py`，8301 行真实数据）

审计器读 `~/.hermes/state.db` 的 `session_model_usage`（41,887 次 API 调用，
input 162M / output 14.9M / cache_read 3.69B）：

| 判据 | 结果 | 证据 |
|---|---|---|
| Q3-A 账单有可归因成本数值 | **GAP** | 只有 65/8301 (0.8%) 行有 known/estimated 成本，其余 `cost_status=unknown` |
| Q3-B task 能区分"评测用途" | **GAP** | task 取值只有 `(unclassified)/approval/vision/compression/title_generation/background_review` —— **全是触发来源，无一是用途** |
| Q3-C 有独立 judge/eval 调用记录面 | **GAP** | 0 条记录带 judge/eval/grade/verif/bench/rubric 标记 |
| Q3-D 熔断器状态含成本维度 | **GAP** | `quota_breaker.json` 只有 fail_streak/paused_jobs/...，无 cost/spend 字段 |

**本机账单画像**：
- cron 会话占 input **49.5%**、cache_read **18.4%**；交互会话占 cache_read **81.6%**
- ★ **cache_read / input = 22.7×** —— 任何以 input 为分母的成本占比都会漏掉缓存命中
  （与既有技能 `agent-finops` 记录的同一口径陷阱，此处给出本机实测倍数）
- cron 口径分层采样：100% = 80.3M input；10% = 8.0M；5% = 4.0M；1% = 0.80M

**结论**：本机**能发现"配额耗尽"，但不能回答"评测烧了多少钱"**。
这是 `agent-finops` 覆盖的生产成本归因之外的**独立盲区**——
现有 `session_model_usage` 表**没有 purpose/task 语义**（task 字段装的是触发来源不是用途），
所以"生产流量 vs 评估抽样"这一分线在数据模型层面就不存在，不是脚本能补的。

## 落地动作（可立刻做）

1. **不要给所有样本统一 k**。先在 golden set 上跑 2–3 次，看分数方差分布，
   按方差分档给不同 k（低方差 1 次、中方差 3 次、高方差 8 次）——这就是 ROBIN-HOOD 的免实现简化版。
2. **判据注入优先于换模型**：给 rubric 加一句任务专属判据（近乎零成本 +3.0pp），
   再叠集成（k=8，+9.8pp）。**别先花力气做 calibration/路由**（已被证伪或被集成吃掉）。
3. **便宜 judge + 集成 + 准则 ≈ 贵 judge + 集成**，成本 1/4。缩小 judge 档位前
   **必须**在自己的 golden set 上测 agreement（换档位前的一次性验证，省的是后面的钱）。
4. **离线评测走 batch**（三家厂商一律 50% 折扣），**rubric 固定不变**以吃满 prompt cache。
5. **分层采样而非平铺**：高危会话 100% 评判 + 其余 5–10% 随机。
   本机对应：cron 评测类任务可先降到 5% 抽检，把 80.3M input 压到 4.0M。
6. **轨迹评估走"确定性预处理 + 单次 judge + 固定预算序列化"**，不要多调用管线。
7. **记账时把 cache_read 单列**（本机 22.7× input），否则成本占比全错。
8. **评测开销要单独一条线**：本机当前做不到（Q3-A/B/C/D 全 GAP），
   最小改动是给 `session_model_usage` 的 task 维度增加**用途**语义
   （如 `purpose=production|eval_judge|eval_golden`），与现有触发来源维度并存。

## 判据（引用本技能前先核这三条）

1. **方差异质性必须先被证实**，否则自适应分配退化成均匀分配还多一层估计误差。
   最小验证：对同一批样本重复评判 3 次，算每样本分数方差，看分布是否跨数量级。
2. **集成收益与温度正相关**（k=8 时 temp 0 → +4.6pp，temp 1.0 → +9.8pp）。
   设 temperature=0 **不能**替代集成。
3. **降 judge 档位前必须先测 agreement**。small judge 省 20×（1/20 ≈ $0.00035 vs $0.0070）的前提是
   "在自己 golden set 上与人标一致"；换档位省的钱是真的，前提也是真的。
   ⚠️ 论文的降本数字多为**聚合口径**，逐行/逐类别差异很大（见 §1 与 §2 的标注）。

## 来源

- arXiv:2602.15481 — *LLM-as-Judge on a Budget*（ROBIN / ROBIN-HOOD，方差自适应预算分配）
- arXiv:2604.13717 — *On Cost-Effective LLM-as-a-Judge Improvement Techniques*（criteria/ensemble/calibration/路由 四技术对照）
- arXiv:2605.23362 — *Instance-Optimal Estimation with Multiple LLM Judges on a Budget*（EST-IVWE, NeurIPS 2026）
- arXiv:2610.03315 — *LiteTrajEval: Lightweight, Rubric-Guided Trajectory Evaluation for Production AI Agents*
- arXiv:2611.34617 — *Evaluating More with Less: Black-Box Test Selection for AI Agents*
- dev.to/ericthompson21 — *Estimating the Cost of Running AI Evaluation Pipelines*（六条成本线 + 可复算公式）
- futureagi.com — *LLM Eval Cost Optimization: 3 Patterns to Cut 80-95%*（cascade/sampling/cache 三层）

## 本机脚本

- `~/.hermes/scripts/verify_judge_budget_claims.py` — 独立复算论文核心主张
  （等价预算换算/标度律/负控），实测全通过
- `~/.hermes/scripts/eval_cost_audit.py` — 本机评测成本归因审计（4 项 GAP + 8 项负控）
- `~/.hermes/self-improvement/scripts/plane_scan.py` — 空白平面扫描器
  （本主题是用它确认 eval_cost 平面在 133 主题 + 2608 技能文档中 0 命中后选的）
