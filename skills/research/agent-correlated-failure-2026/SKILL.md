---
name: agent-correlated-failure-2026
description: Agent 群体相关失效 / 单一种植 — 多 agent 冗余为何不能消除共同原因失败，附本机 cron 舰队实测审计器
trigger: 多 agent 冗余/投票/辩论/仲裁/降级链/多供应商容灾/子 agent 群体/cron 舰队可靠性/共用同一把 key/配额池耗尽导致全部任务失败/monoculture/相关失效/共败
version: "1.0"
author: saber
tags: [agent, reliability, monoculture, correlated-failure, redundancy, quota, cron, fault-tolerance]
related_skills: [agent-failure-attribution-2026, agent-orchestration, agent-runtime-guardrails, hermes-ops-playbook, minimax-full]
---

# Agent 群体相关失效 / 单一种植（2026）

## When to Use

- 要给「多 agent 加冗余」做**可靠性论证**（投票 / 辩论 / 仲裁 / 降级链 / 多供应商容灾）
- 多个 job / 子 agent 共用同一把 API key、同一端点、同一配额池，担心「一个挂大家一起挂」
- cron 舰队整体可用性下降，但**每个 job 单独看失败率都不高**
- 降级链加了 fallback 却没提升可用性，需要解释为什么
- 要判断「换供应商」到底有没有消除相关失效

## When NOT to Use

- 单个 agent 自身的错误归因（工具失败 / 参数错 / 截断）→ `agent-failure-attribution-2026`
- 单体服务的容灾设计（DB/网络层）→ 不适用本技能的 LLM 特有度量
- 只是想加一个 fallback 却没做可靠性论证 → 直接改 `config.yaml` 即可

---

## 一、核心命题（2026 年的实证结论）

> **「多 agent 冗余」和「多供应商冗余」都建立在「错误相互独立」这个假设上，
> 而这个假设在 LLM agent 上是错的。**

三个互相印证的来源：

| 来源 | 关键实测 | 结论 |
|---|---|---|
| ACM AI Letters 2026, Vol.1 Iss.4, doi [10.1145/3847307](https://dl.acm.org/doi/10.1145/3847307) | 4 个独立 GPT-4o 实例在冷门事实上 **56%** 给出一致错误答案；独立性预期 0.39%（**≈140× 违反**） | 错误高度相关 |
| 同上，**预注册跨家族复现** | GPT-4o / Claude Sonnet 4.6 / Llama-3.3-70B 三家族一致率 **55%**，与同家族 56% 无显著差异（单侧 binomial **p=0.41**） | **换供应商不能消除相关失效** |
| arXiv:[2611.07140](https://arxiv.org/abs/2611.07140) | beta-factor 分解：共同原因占比 γ；**γ=1 时加再多冗余也不会比最强单 agent 更可靠** | 共同原因是硬地板 |
| Gradient Institute 2025《Risk Analysis Techniques for Governed LLM-based MAS》([arXiv:2508.05687](https://arxiv.org/abs/2508.05687)) | **Monoculture Collapse（单一种植崩塌）**：所有 agent 同一 base model → 相关脆弱性；冗余反而可能同刻全灭，「共识外观」掩盖集体错误 | 单一种植是系统级风险 |
| PNAS《Language model teams as distributed systems》([10.1073/pnas.2612825123](https://www.pnas.org/doi/full/10.1073/pnas.2612825123)) | 同质 agent（同一 base model）**相关失效**，多数投票提供的保护远低于独立性预期；协调者本身是单点 | 拓扑也救不了同质性 |

### 三个可区分的轴（Rai & Madisetti 的三相框架）

1. **ΔH 自信心**：模型在罕见查询上是否真的变不确定。
   GPT-4o ΔH=+0.008 SD（几乎不变）｜Llama-3.3-70B +0.296｜Claude Sonnet 4.6 **+0.475**。
2. **βM 抗同侪性**：被同侪给出**自信但错误**的答案时是否会拒绝。
   GPT-4o βM=0.40｜Llama βM=0.082｜**Claude βM=1.00（照单全收）**。
   → **ΔH 与 βM 解耦**：「更自信」不等于「更会质疑」。
3. **ρ 错误相关度**：不同实例的错误是否独立。

> **实践含义**：提升自信心**不会**带来抗同侪性。抗同侪性需要专门的
> peer-adversarial 训练数据（形如 `(x, y_peer, c_peer, correct_peer)`），
> 目前主流管线里根本没有这种信号。

### 验证者身份是一等设计变量

同一批错误，换验证者，误差传播率差 **42 个百分点**：
Claude Sonnet 4.6 捕获 78%（传播 22%）｜Llama-3.3-70B 只捕获 36%（传播 64%）。
「任何校准过的模型都是等价验证者」这个假设不成立。
盲验 vs 全透明验的差异还能区分两种失效：
Claude 暴露推理后传播率 30%→22%（**推理驱动的验证**），
Llama 两种条件都是 64%（**知识缺口**，不是推理问题）。

---

## 二、本机实测：Hermes cron 舰队就是一个单一种植样本

审计脚本：`scripts/correlated_failure_audit.py`（只读）

```bash
python3 ~/.hermes/skills/research/agent-correlated-failure-2026/scripts/correlated_failure_audit.py
python3 ~/.hermes/skills/research/agent-correlated-failure-2026/scripts/correlated_failure_audit.py --json
python3 ~/.hermes/skills/research/agent-correlated-failure-2026/scripts/correlated_failure_audit.py --self-test
```

### 2026-12-25 实测结果（15 job：7 个 agent 型 + 8 个脚本型）

**单一种植度**
```
主模型        : custom:minimax/MiniMax-M3.1-Flash
fallback      : minimax/DeepSeek-Flash → https://api.minimax.chat/anthropic
                minimax/MiniMax-M4      → https://api.minimax.chat/anthropic
实际 key      : MINIMAX_API_KEY （唯一一把）
实际端点      : https://api.minimax.chat/anthropic （唯一一个）
⇒ 共用同一把 key : 是 ⚠ 单一种植
⇒ 共用同一端点   : 是 ⚠ 单一种植
```
> **现有的「fallback 链」不是冗余，是同一条队列换了个窗口。**
> 三个模型（M3.1-Flash / DeepSeek-Flash / M4）共用一把 key、同一个端点、
> 同一个计费池 —— 按 arXiv:2611.07140 的 beta-factor 分解，
> 这三个的 γ（共同原因占比）≈ 1。

**相关度 ρ（联合失效口径）**
```
有 agent 运行记录的日期数        : 66
其中至少 1 个失败的日期数        : 34
★ 当天所有 agent job 全失败的日   : 9
观测联合失效率                  : 0.1364
独立性预期 (p^n 加权)            : 0.0464
⇒ 联合失效 ρ_ratio               : 2.94×  → 强正相关（单一种植指纹）

条件指纹 P(全失败 | 至少一个失败): 观测 0.7059 vs 独立性预期 0.1661
⇒ 条件相关倍数                    : 4.25×
```
> **一旦某个 job 撞了配额墙，当天其余 agent 有 70.6% 概率跟着一起死** ——
> 独立假设下只有 16.6%。

**级联检验（区分「共享池级联」与「各自随机失败」）**
```
后续失败率 | 当天首跑失败 : 31/62 = 50.0%
后续失败率 | 当天首跑成功 : 14/56 = 25.0%
⇒ 级联倍数                : 2.00×
★ 整日全灭的天数           : 8
```
> 首跑撞墙后，后续 agent 的失败概率翻倍。**这就是共同原因的指纹。**

**根因分布（根因优先于包装异常）**
```
34  quota/HTTP 429      (MiniMax 2067 Token Plan 用量上限)
26  quota/HTTP 402      (insufficient balance)
 9  GatewayUnavailable
 6  unknown
⇒ 配额类占比 60/75 = 80.0%  → 主导根因 = 共享配额池耗尽
```

**全灭日实测**
```
2026-12-22: 5/5 个 agent job 失败 ★全灭
2026-12-23: 3/3 ★全灭
2026-10-26: 3/3 ★全灭   2026-10-27: 3/3 ★全灭
2026-10-09/10/11/12/13: 2/2 ★全灭（连续 5 天）
```

---

## 三、审计脚本学到的三个坑（照抄即可，别重踩）

### 坑 1：相关度要用「联合失效」，不能用「≥2 个失败」

用「当天 ≥2 个 agent job 失败」做统计量，会被大量「全都没失败」的日子稀释：
本机算出来是 **0.93×（看起来毫无相关）**——假阴性。
换成**联合失效**（当天所有 agent job 全失败）立刻是 **2.94×**。
> 通用教训：**度量口径要贴着机制选**。共同原因失效的指纹是「一起死」，
> 不是「有两个死」。文献里也是看一致性（n 个 agent 同时答对的比例），不是两两重合。

### 坑 2：根因必须优先于包装异常

本机所有配额失败在 traceback 里的**最后一行**都是
`RuntimeError: HTTP 429: ... (2067)`，但**上面几行**是 `Traceback (most recent call last)`。
先用 `Traceback` 匹配 → 全部误分类成 Traceback，配额占比被算成 **0%**，
差点得出「跟配额无关」的错误结论。
> 修法：正则**先匹配带编号的根因码**（2067/2056/402/429），再匹配异常类型名。

### 坑 3：合成反例必须保证「日期唯一」

自检里造合成数据时用 `f"2026-01-{day % 28 + 1:02d}"`，
200 天塌陷成 28 天且日期重复 → 级联检验分不出「首跑」和「后续」，
级联倍数算出来是 `None`，自检直接 FAIL。**只跑真实安装永远发现不了这个 bug。**

---

## 四、加固建议（按性价比排序）

1. **引入真正的异源路径** —— 这是唯一能压低 γ 的办法。
   同供应商不同模型**不算**异源（同 key、同端点、同池）。
   本机现状：DeepSeek-Flash 走 `api.minimax.chat/anthropic`，与主模型同一把 key
   → **它降级不了配额耗尽**，只能扛住「某个模型不可用」这一类故障。
   真正要抗配额墙，得有一把**不同供应商**的 key。
2. **错峰（jitter）** —— 降低同刻撞同一池的**并发**。
   本机 08:00 同时跑 `Daily Evolution Report` / `规则怪谈` / `UAV` 三家，
   23:00 又叠 `自主进化日报` + `自主进化周报`。把它们错开，
   单个 job 的额度需求被摊薄，级联倍数会下降。
   （但注意：错峰只缓解**并发**压力，对**累计耗尽**无效。）
3. **监控指标换成「共败率」** —— 单 job 失败率会掩盖系统实际可用性。
   本机单 job 失败率 22%~49% 看着不低，但真正致命的是
   「9 天全灭」——这 9 天里 7 个 agent 型 job 同时不可用。
4. **no-agent 脚本 job 是天然的异质成分** ——
   8 个脚本型 job 不消耗模型配额，即使全 agent job 都死了它们仍在跑。
   但它们与 agent job 共享**同一个网关/调度器** ⇒ 那是**架构单点**，不是模型单点。
   「Gateway draining / service_draining」9 次就是这么来的。
5. **别把共识当验证**（Consensus is not verification, arXiv:2603.06612）。
   多 agent 一致只说明它们**错得一样**，不说明它们对。
   本机场景下唯一可靠的「验证」是**外部事实源**（平台回读、文件落盘校验），
   不是另一个 agent 的点头。

---

## 五、验收与复现

```bash
# 1) 自检（合成正反例都必须通过）
python3 ~/.hermes/skills/research/agent-correlated-failure-2026/scripts/correlated_failure_audit.py --self-test
# 期望：SELF-TEST: PASS
#   单一种植 联合失效率 >> 独立；单一种植 ρ_ratio >= 2；独立不误报高相关；
#   单一种植级联倍数 > 1.2；独立级联倍数 < 1.2；空输入返回 0
#   实测：T1 联合失效率 0.1000 / ρ 191× / 级联 12.75×；T2 0.0250 / ρ 1.12× / 级联 1.02×

# 2) 真实安装
python3 ~/.hermes/skills/research/agent-correlated-failure-2026/scripts/correlated_failure_audit.py
```

脚本**只读**，不写任何文件、不改 cron 配置。

---

## 六、来源

| 标题 | 链接 |
|---|---|
| When Too Many Cooks Spoil the Broth: Three Failure Modes of Multi-Agent LLM Reliability (ACM AI Letters 2026) | https://dl.acm.org/doi/10.1145/3847307 |
| More Agents, More Reliable? System-Level Reliability of Multi-Agent LLMs under Operational-Profile Uncertainty (arXiv 2611.07140) | https://arxiv.org/abs/2611.07140 |
| Risk Analysis Techniques for Governed LLM-based Multi-Agent Systems (Gradient Institute 2025) | https://arxiv.org/abs/2508.05687 |
| Language model teams as distributed systems (PNAS) | https://www.pnas.org/doi/full/10.1073/pnas.2612825123 |
| Why Do Multi-Agent LLM Systems Fail? (MAST, NeurIPS 2025) | https://arxiv.org/abs/2503.13657 |
| SoK: When Safe Agents Fail Together (arXiv 2609.00595) | https://arxiv.org/abs/2609.00595 |
| Consensus is not verification: Failure modes of multi-agent LLM aggregation | https://arxiv.org/abs/2603.06612 |

---

## 七、本机数据来源

- `~/.hermes/cron/jobs.json` —— 15 个 job 的模型来源与调度
- `~/.hermes/cron/output/<job_id>/<ts>.md` —— 每次运行的产物，首行 `(FAILED)` 即失败
- `~/.hermes/cron/executions.db` / `cron_incidents` —— 执行与事故记录
- `~/.hermes/config.yaml` —— `model.default` 与 `fallback_providers`（含 `api_key_env`/`base_url`）

> 口径提醒：标准 cron prompt 模板里**自带** `[CRON_FAILURE]` 字面量，
> 全文 grep 会 100% 假阳性。判定成败只看**首行** `# Cron Job: <名> (FAILED)`。
