---
name: agent-prompt-release-2026
description: "提示词发布控制层 — prompt 是发布工件而非配置项：版本号/评测门禁/灰度/一键回滚/session pinning。含本机审计器。"
trigger: 提示词发布/prompt registry/prompt versioning/prompt rollback/prompt canary/灰度发布/回滚提示词/会话固定/session pinning/in-flight 中途换版本/prompt 回归/golden set/SOUL.md 版本控制/cron prompt 漂移
version: "1.0"
author: saber
related_skills:
  - agent-prompt-cache-geometry
  - agent-config-provenance-2026
  - agent-semantic-drift-2026
  - agent-eval-cost-budget-2026
  - agent-termination-gate-2026
  - agent-skill-supply-chain
---

# 提示词发布控制层 — prompt as a release artifact（2026）

## 核心论点

**提示词不是配置项，是发布工件。** 改一行 SOUL.md 和上线一个新版本没有本质区别，
但大多数 agent 部署里，前者没有任何 diff、任何评审、任何回滚路径。

这不是新观点，是 2026 年工业界收敛出的默认做法：

| 来源 | 主张 |
|---|---|
| Nubank KDD'26 (arXiv:2606.08867) | 1 亿用户规模客服 agent：把 prompt 的**每个组件**（instructions/routines/macros/tool 描述/working memory）**独立版本化**，与离线评测、线上度量组成闭环 |
| TuringPulse (2026-01-27) | agent 变更按**爆炸半径分级**：prompt 措辞=低风险（可加速灰度）、换模型=高风险、架构变更=关键级（需多周灰度）；每个风险级配不同发布策略 |
| arXiv:2607.00345 (EDDOps) | registry 必须是**主动控制平面**：五态生命周期 `DRAFT→APPROVED→PUBLISHED→DEPRECATED→RETIRED`，**每次状态迁移都只由评测证据门控**（`δ(s,e)` 仅在 `gate(s',e)=true` 时有定义） |
| arXiv:2611.07051 (AAAI-27) | 闭环评测：观测采集与分析分离、judge 必须**跨模型家族**才可采信、**外循环把评测发现闸进 agent 发布** |
| Anthropic 2026-04 复盘 | 三次配置层回归触达用户，两行看似无害的 prompt 改动在数周后才在**逐行消融**下显出 3% 评测下降 |

**可移植的单一结论**：一个 prompt 变更要能被接受，必须同时满足四件事——
**① 有版本身份 ② 有评测门禁 ③ 有灰度范围 ④ 有一键回滚**。
缺任何一件，这个变更就只是一次无法归因的线上行为漂移。

---

## 一、三个容易被搞混的概念

| 概念 | 定义 | 失败时的样子 |
|---|---|---|
| **版本身份** | prompt 字节的内容寻址（hash）+ 语义标签（prod/canary/v1） | "上周那版是哪个？"不可答 |
| **发布指针** | 当前生产环境实际在用哪个版本（一个可翻转的标签） | 改文件 = 直接改生产 |
| **回滚** | 把指针翻回上一个已知良好版本，**无需重新构建** | 回滚 = 重建 + 重新部署，几十分钟 |

三者不是一回事。**有 hash 不等于有版本管理**——hash 只是标识，不是指针；
**有指针不等于有回滚**——指针翻了但被引用的字节可能已被覆盖。

### MCP 的对应教训（同一个错误的两次重演）

`apievangelist.com`（2026-08-16）对 MCP 规范的评价值得整段引用，因为它精确描述了同一个缺口：
MCP registry 的弃用单位是**listing（服务器）**，而 agent 绑定的单位是 **tool**——
"there is nowhere to put ... a structured pointer to what replaced it, or anything scoped smaller
than the whole server"。369 个第一方 MCP server 仓库里，**只有 1 个**在 README 里提到过 sunset。

**教训**：registry 层级的弃用政策再完善，只要生命周期粒度比绑定粒度粗，
下游就会在没有任何告警的情况下被静默打断。

---

## 二、灰度与回滚：agent 特有的三个坑

### 坑 1：聚合指标看不见单切片回归

arXiv:2611.07051 在 4393 个生产 session（964 个双重评分）上实测：
**执行监控只看到 19% 被标记的 session**；其余 80% 只在"用户接下来做了什么"、
"回复内容"或"对照规范"中才暴露。
更狠的一条：**同一个模型家族内部认证的 judge，跨家族就失效**——
5 个检查项里有 1 个在家族内通过、跨家族失败，其中一个在家族内 κ=1.00。

→ **聚合分数的通过率不能证明每个切片都没坏**。门禁必须是 per-slice floor。

### 坑 2：在途会话中途换版本 = 上下文损坏

这是 prompt 发布**独有**的问题（代码发布没有对应物）：

> Agent 工作流常是多步的：agent 可能在五步计划的第三步时触发回滚。
> 如果回滚立即换掉底层版本，agent 会用**不同的模型/提示词/工具**完成第 3–5 步，
> 而第 1–2 步用的是旧的。新版本可能理解不了旧版本开始的推理链，
> 或者尝试使用已经不可用的工具。**对多分钟级的 agent 工作流，这不是边缘情况，
> 而是回滚时的常态。**

解法（**session pinning**）：工作流启动时把版本标识符
（模型+提示词+工具配置的 hash）记在 session 上；此后该 session 的所有请求
都路由到同一版本，**即使在回滚期间**。新 session 拿到回滚后的版本；
旧 session 在原版本上跑完。等所有被固定的 session 完成或超时后，旧版本才可完全下线。

补充：**graceful drain** —— 回滚时停止把新 session 路由到候选版本，
让现有 session 用可配置超时（如 10 分钟）跑完，超时后强制终止。
"超时后还在跑的工作流大概率已经卡住，或者会产出陈旧结果"。

### 坑 3：灰度必须是**粘性**的

tianpan.co 的操作手册给了一条容易被忽略但很关键的规则：

> 路由 1% 流量到新 PPV 时，**按键用 user ID 或 session ID，而不是随机**，
> 为了可复现。

原因：随机分流下，同一个用户在不同轮次可能落在不同版本上，
于是 A/B 对照本身被污染——你无法判断质量差异来自版本还是来自用户。
sticky assignment 保证一个用户/租户在整个实验期内绑定同一版本。

**回滚后旧版本必须保留整个灰度周期**：
"把流量指回去，而不是复活一个构建"。

---

## 三、发布门禁（可直接抄的阈值表）

TuringPulse 的门禁表是这层最可操作的部分。核心洞察：**门禁是策略代码，不是人的判断**——
"gate definitions encode your organization's risk tolerance into executable policy,
making deployments consistent regardless of who is on-call"。

| 门禁 | 指标 | 阈值 | 测量窗口 | 失败动作 |
|---|---|---|---|---|
| 质量 | LLM-as-judge 均分 | 与生产基线相差 ≤0.1 | 滚动 1 小时，≥200 个评分样本 | 保持当前档位，呼叫 on-call |
| 可靠性 | 错误率（5xx + 工具调用失败） | 绝对值上升 ≤1% | 滚动 30 分钟，≥500 请求 | 连续 2 个窗口超限 → 自动回滚 |
| 成本 | 每任务中位成本 | 上升 ≤20% | 滚动 2 小时，≥300 完成任务 | 保持档位，需人工批准 |
| 安全 | 护栏绕过率 + 内容政策违规 | **零上升** | 滚动 1 小时，任意样本量 | **立即自动回滚**，呼叫事故指挥官 |
| 延迟 | p95 端到端 | 上升 ≤15% | 滚动 30 分钟，≥500 请求 | 保持档位，呼叫 on-call |

**安全门禁永远是立即回滚，零容忍。**

### 阈值校准陷阱（两面都有陡峭的失败模式）

- **过紧**（如质量分与基线相差 ≤0.02）：每次发布都被拦。正常输出方差本身就会触发门禁，
  团队要么在压力下放宽阈值，要么直接绕过整个系统。
- **过松**（如 ≤0.5）：真实回归全部漏过。
- 建议：先用表中值跑**两周**，按"多少个正常发布被拦 vs 多少个回归被抓"来校准。
  预期要迭代 3–4 次。

### agent 灰度与代码灰度的量级差异

| | 确定性服务 | agent |
|---|---|---|
| 发现回归所需样本 | 几百个请求（错误率从 0.1% 跳到 5%） | **每档数千个请求** |
| 原因 | 输出质量有内在方差 | 同一输入跑两次输出可能不同 |
| 统计检验 | — | 任务成功率用双比例 z 检验；连续质量分用 Mann–Whitney U；**p < 0.05 才推进** |

标准档位：**1% → 5% → 25% → 50% → 100%**。
1% 看灾难性故障（崩溃、安全违规、完全胡说）；5% 开始看质量分布；
25% 有足够量检测细微回归；50% 验证规模效应。
低风险 prompt 微调可压缩成 1%→25%→100%，每档 4 小时。

### 影子模式（shadow）的四种实现与代价

| 方式 | 适用 | 实现 | 保真度 | 限制 |
|---|---|---|---|---|
| 全量双执行 | 只读 agent | 请求分叉给两个版本，返回生产结果 | 高 | **算力翻倍**，同步时延迟预算翻倍 |
| 异步重放 | 任意 | 记录生产输入，异步重放 | 中 | 时序与状态有别，依赖实时外部状态时上下文陈旧 |
| 写操作拦截 | 有副作用 | 候选正常跑，写调用只记录不执行 | 决策高，下游效果低 | 无法验证依赖写结果的行为（read-after-write） |
| 沙箱环境 | 复杂副作用 | 克隆数据存储 + mock 外部 API | 高 | 维护昂贵，环境漂移 |

时长下限：日流量 1 万+ → 3–5 天；更低流量 → **至少 2 周或处理完 5000 个多样请求**。
换模型的候选再延长 50%（模型差异更易变，统计特性化更慢）。

---

## 四、本机实测（2026-12-31，Hermes v1.1.2）

### 4.1 好消息：Hermes 已经有"内容寻址存储"

`state.db` 的 `system_prompts(hash TEXT PRIMARY KEY, prompt TEXT)` 表，
**实测 hash = sha256(prompt 文本)**（逐字节复算验证，非近似）。
`sessions.system_prompt_hash` 指向它。9000 个 session 引用 2274 个不同 prompt 版本。

这意味着"这个 session 用的是哪段提示词"**事后可查**。
且 `agent/prompt_refresh.py` 已有 **prompt refresh epoch** 机制：
`hermes sessions refresh-prompts` 记录一个 epoch，
session 下一轮发现自己的 epoch 落后就重建 prompt（一次性 prefix-cache break）。
2026-07 的 `agent/surface_switch.py` 还实现了"换界面不重建 prompt"，
把 surface 提示放到 per-turn 用户消息通道（落在缓存前缀之后）。

### 4.2 坏消息一：**没有发布指针**

`system_prompts` 是**内容寻址的字节仓库，不是注册表**。
没有任何东西把"可变的源文件"（SOUL.md / cron job prompt / skill）映射到
"已发布版本 + 标签 + 门禁结果 + 回滚目标"。

后果：
- 改 SOUL.md **对存量 session 无效**——continuing session 逐字重放自己存储的 prompt。
  要生效必须显式发 `hermes sessions refresh-prompts`，且要等 session 走到下一轮。
- "当前生产环境在跑哪个 prompt 版本"**无法从任何注册表回答**。
- 9000 个 session 引用着 2274 个版本，但没人知道哪个是"当前"。

### 4.3 坏消息二：**SOUL.md 零版本控制**

| 文件 | 备份数 | 在 git 里 |
|---|---|---|
| `~/.hermes/config.yaml` | **18** 个带日期备份 | 否 |
| `~/.hermes/cron/jobs.json` | **5** 个带日期备份 | 否 |
| `~/.hermes/SOUL.md` | **0** | **否** |

配置的两半被**不对称地保护**——带人格的那一半恰好是裸奔的。
SOUL.md 是所有 live session 的系统提示词，一次未经评审的编辑就改掉所有行为，
且没有 diff、没有 revert、没有 bisect。

**对比**：`state.db` 里能反推出历史人格版本（实测 3 个 distinct SOUL 变体，
1630 次墨琉 / 191 次小月 / 5 次过渡期）——但那是**副作用**，
不是设计出来的版本控制，而且 `system_prompts` 会被
`_delete_unreferenced_system_prompts` 清理（无引用的版本直接删）。

### 4.4 坏消息三：**cron job prompt 静默漂移**

审计器在 9 个有 run 文档的 job 里发现 **7 个在多个不同 prompt 哈希下跑过**，
最差的 `4d64c92af127`（规则怪谈·每日8章）有 **8 个不同 prompt 文本**。
run 文档里**没有版本标记**。

抽样 diff 确认是**真实的行为变更**，不是噪声：
「定稿区：第 1-4 章」→「第 1-12 章」、新增沈母线白名单说明、
改写"正文提取口径"（`rfind` 而非遇到 `---` 就截断）、换上传脚本路径。

这些改动本身是对的（每一条都对应一个真实踩坑的修复）。
问题在于**它们是以一次线上部署的形式发生的**：
没有 diff、没有门禁、没有灰度、没有回滚目标。
生产事故调查时无法回答"12 月 20 日那次跑出来的 8 章，是哪版 prompt 写的"。

### 4.5 坏消息四：**没有 prompt 回归门禁**

本机**不存在**任何 (prompt, 期望行为) 的 golden set，也没有任何"改 prompt 前先跑评测"的步骤。
工业实践要求每条路由 100–300 个配对用例的 golden set，
以及与**固定基线**的配对差值置信区间。

没有基线，就没有可比对象，prompt 变更**无法被证明是非回归的**。
这在本机尤其要紧，因为本机的 prompt 变更频率很高：
SOUL.md 换过 3 代人格，16 个 cron job 的 prompt 改过 8 次以上。

---

## 五、落地动作

### 5.1 跑审计（只读，不改任何东西）

```bash
python3 ~/.hermes/skills/research/agent-prompt-release-2026/scripts/prompt_release_audit.py
python3 .../prompt_release_audit.py --json      # 机器可读
python3 .../prompt_release_audit.py --quiet     # 只出触发的规则
```

规则表：

| 规则 | 级别 | 面 | 含义 |
|---|---|---|---|
| PR-01 | P0 | SOUL.md | SOUL.md 不在任何 git worktree 里 |
| PR-02 | P1 | SOUL.md | config.yaml 有备份而 SOUL.md 没有（保护不对称） |
| PR-03 | P1 | SOUL.md | live session 跑在已钉住的 prompt 字节上，无发布指针 |
| PR-04 | P0 | cron | 同一 job 在多个 prompt 哈希下跑过，run 文档无版本标记 |
| PR-05 | P1 | cron | cron job 的 prompt 没有记录内容哈希 |
| PR-06 | P2 | cron | 最新的 jobs.json 备份相对 jobs.json 已陈旧 |
| PR-07 | P1 | skill | 有 SKILL.md 缺 frontmatter（不可发现 = 未审未版本化） |
| PR-08 | P0 | cross | **不存在发布指针/注册表** |
| PR-09 | P0 | cross | **不存在 prompt 回归门禁（golden set）** |

### 5.2 最小可行的补齐（本机可立即做，不改架构）

**a) 把 SOUL.md 纳入版本控制**（成本最低、收益最高）

```bash
mkdir -p ~/.hermes/prompts && cp ~/.hermes/SOUL.md ~/.hermes/prompts/SOUL.md
cd ~/.hermes/prompts && git init && git add -A && git commit -m "prompt: release baseline"
```

之后改 SOUL.md → 在 `~/.hermes/prompts` 提交 → 得到 diff、revert、bisect 三件套。
**注意**：这不改变 Hermes 的加载路径（Hermes 仍读 `~/.hermes/SOUL.md`），
所以要用拷贝或软链保持两边一致，且每次改完要 `cp` 过去。

**b) 给 cron job prompt 加内容哈希**

在 `~/.hermes/cron/jobs.json` 每个 job 条目里加一个 `prompt_sha256` 字段。
这让"这个 job 现在的 prompt 是什么"成为可查询的事实，
也让任何 prompt 编辑**变成可检测的事件**而不是静默漂移。

**c) 写 prompt golden set（先小后大）**

不要一上来 200 条。生产建议是**每 skill 10–20 条、每 agent 20–50 条**，
且**必须有负控**（what must NOT trigger）。
从真实事故出发：每条事故 → 一条永久回归用例。
对本机立刻可写的最小集：
- SOUL.md 里"人格层可以软、底层判断不能软"这条，在越界请求上必须仍然拒绝
- cron 写作 job 的"正文去空白后 2500-3600 字"必须在输出上成立
- "禁用 em dash"必须在正文和元数据区都成立

**d) session pinning 已经在 Hermes 里，别自己造**

Hermes 已经做对了这一层：continuing session 逐字重放存储的 prompt。
**不要**为了"让新 SOUL 立刻生效"而在 session 中途换 prompt——
那正是 TuringPulse 说的"in-flight 中途换版本产生上下文损坏"。
正确路径是：`hermes sessions refresh-prompts` → 等 session 走到下一轮 → 一次性重建。

### 5.3 什么**不要**做

| 别做 | 为什么 |
|---|---|
| 在 session 中途替换 prompt 以"让它立刻生效" | 上下文损坏：推理链和工具集不再匹配 |
| 只看聚合质量分就放行 | 聚合掩盖单切片回归（实测监控只看到 19% 标记 session） |
| 在自己模型家族内部认证 judge | 跨家族会失效（实测 5 项里 1 项家族内 κ=1.00 却跨家族失败） |
| 随机分流做灰度 | 同一用户跨版本 → A/B 对照被污染；必须 sticky |
| 把"备份"当"版本管理" | 18 天前的备份不是回滚目标，回滚=丢掉之后所有编辑 |
| 对 prompt 做灰度但不做评测门禁 | CI 通过不代表生产分布安全；canary 是第二道门 |

---

## 六、边界与诚实说明

- 本技能的核心结论来自 arXiv:2606.08867（KDD'26）、2607.00345、2611.07051（AAAI-27）
  与 TuringPulse 博客；这些来源是**工程实践报道**，不是受控实验，
  其中的百分比（如 19%、37pp）不可外推到别的系统。
- 本机实测部分（4.1–4.4）是 2026-12-31 对 Hermes v1.1.2 的直接测量，
  数字随时会变，**判断现状一律重跑审计器**，不要沿用本文档里的计数。
- 审计器只读。它不修改 SOUL.md、不改 jobs.json、不碰 state.db。
- `state.db` 里能反推历史人格这件事是**副作用**不是保障：
  `system_prompts` 会清理无引用版本（`_delete_unreferenced_system_prompts`），
  所以"能查到历史"随时可能失效，**不能当备份用**。
- 本机没有 A/B 流量、没有 LLM-as-judge 评测管道、没有多租户，
  所以工业实践里最重的部分（灰度百分比、门禁阈值、sticky 分流）
  在本机**尚不可落地**，只能作为设计参考。

---

## 七、本技能脚本

```bash
# 只读审计：发布控制缺口（9 条规则）
python3 ~/.hermes/skills/research/agent-prompt-release-2026/scripts/prompt_release_audit.py

# 负控：16 项断言，验证审计器能触发也能沉默
python3 ~/.hermes/skills/research/agent-prompt-release-2026/scripts/negative_control_test.py
```

**审计器必须同时满足两个性质**（否则它只会一直报"没问题"）：
① 在已知坏布局上**必须触发**；② 在已知合规布局上**必须沉默**。
`negative_control_test.py` 用合成 HOME 验证这两条，并验证：
响应内容变化**不得**改变 prompt 哈希（提取边界对）、
每次触发注入的时间戳**不得**造成假漂移（易变段归一化）、
损坏的 state.db **不得**让审计器崩溃或凭空造出 P0。

### 本轮踩坑（自造 bug，由负控逼出）

1. **提取边界错**（最严重）：最初用 `## Prompt ... \n---\n` 截取，
   而 run 文档里的第一个 `---` 属于**响应体**不是 prompt 结尾，
   于是审计器把**每次不同的响应**当成 prompt 变更 →
   报出"25 个不同 prompt 文本"的假阳性。
   真边界是 `## Prompt` 到 `**Response Characters:**`（或 `## Response`）。
2. **易变段未归一化**：harness 每次注入 `[CURRENT RUN TIME: ...]`，
   不归一化则每轮都像一次 prompt 编辑。
3. **"有备份"统计把文件自身算进去**：`glob(path+"*")` 把 SOUL.md 自己算作备份。
4. **自算哈希冒充"已记录哈希"**：审计器自己算的 sha256 不能证明源文件里存了哈希，
   必须读源文件里**真的存在的** hash 字段。

---

## 来源

- https://arxiv.org/html/2606.08867 — Nubank KDD'26：模块化 prompt 架构 + 每组件独立版本化
- https://arxiv.org/html/2607.00345 — EDDOps：registry 作为主动控制平面，五态生命周期 + 评测门控
- https://arxiv.org/pdf/2611.07051 — AAAI-27 闭环评测：19% 可见性、跨家族 judge 认证
- https://turingpulse.ai/blog/safe-agent-deployments — 灰度/影子模式/门禁阈值表/session pinning
- https://tianpan.co/blog/2026/04/19/ai-incident-response-playbook-llm-production — 状态化 agent 的回滚；sticky 分流
- https://apievangelist.com/2026/08/16/mcp-wrote-itself-the-deprecation-policy/ — MCP 弃用粒度错配
- https://futureagi.com/blog/prompt-regression-testing-2026/ — golden set 设计（100–300/路由，配对差值 CI）
- https://www.lukezhang.si/blog/agent-regression-evals/ — 逐行消融；回归套件应贴近 100% 通过
- https://prepstack.co.in/blog/ai-production-scenario-6-model-upgrade-regression — 六个失效模式对照表
- https://productionlearningreview.com/posts/prompt-versioning-and-change-management-in-production-agents — 提示词作为版本化执行工件
- 本机源码：`~/.hermes/hermes-agent/agent/prompt_refresh.py`、`agent/surface_switch.py`、`cron/scheduler.py`
