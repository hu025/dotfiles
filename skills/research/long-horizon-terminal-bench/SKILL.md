---
name: long-horizon-terminal-bench
description: LHTB 长程终端基准（arXiv:2607.08964）的评测方法论与失败模式分析。含 dense reward 分级评分、false finish 误报完成、harness>预算的实证、continue-until-timeout 验收循环、verifier 隔离与防污染规范。用于设计长任务验收、agent 自检时机、以及"做完了≠做对了"的校准。
description_zh: LHTB 长程 agent 基准的评测方法论与失败模式：dense reward 分级、false finish 早退误判、harness 比预算更重要、continue-until-timeout 验收循环、verifier 隔离防污染。
triggers: [long horizon, 长程任务, 长任务, dense reward, 稠密奖励, partial credit, 部分得分, false finish, 误报完成, 提前停止, 停止时机, stopping judgment, continue until timeout, 验收循环, 隐藏验证器, hidden verifier, 防污染, contamination, LHTB, Terminal-Bench, Harbor, terminus-2, time budget, 时间预算, 预算耗尽, 自验证, self-verification]
owner: hermes-evolution
updated: 2026-12-15
tags: [agentic-ai, benchmark, long-horizon, evaluation, dense-reward, self-verification, harness-design]
---

# Long-Horizon Terminal-Bench — 长程 Agent 的评测方法论与失败模式

> 与 `research/agent-context-compression-policy` **互补不重叠**：
> 那份讲**怎么省 token**（压缩什么/何时压）。
> 这份讲**长任务里 agent 在哪一步崩**（时间预算怎么花、何时该停、什么算完成），
> 以及**怎么设计验收才能测出真实进度**。

---

## 0. 一句话核心结论（最高价值）

> **长程任务的主瓶颈不是"每一步做对不对"，而是"能不能把做对的事攒成一个成品"。**
> 实测：**79% 的未解决 run 是预算耗尽时仍在干活**（不是崩了），
> **19% 是提前自停**（其中 14 个 run 分数已 ≥0.75 却提前收工）。
>
> 推论：**加时长/加 token 收益远小于改 harness**——
> 同一模型 DeepSeek V4 Flash 换 harness 后 90 分钟得 0.602，
> 原 harness 给 3 小时只有 0.455。

---

## 1. 基准是什么

| 项 | LHTB 1.0（论文 v3，2026-10） | LHTB 2.0（仓库，2026-10） |
|---|---|---|
| 任务数 | 46 | **77**（原 46 + 新 31） |
| 领域 | 9 类 | 13 类（新增地理制图 / 文档OCR / 生命科学化学 / 物理仿真信号控制） |
| 模型数 | 17（论文 v3） | 15 |
| Agent harness | Terminus-2（统一） | Terminus-2（统一） |
| 每任务预算 | 90 分钟 | **3 小时**（`override_timeout_sec: 10800`） |
| 验收检查点 | 结束时一次 | **每 30 分钟一次** |
| 最优成绩 | Grok 4.5：0.51 均值分 / 13 解（28.3%） | GPT-6-astra：0.687 / 36 解 |
| 环境 | Docker 容器化 | Docker + 分离 verifier 镜像 |

**版本漂移警告**：arXiv 摘要（v1, 7月）写"15 模型 / 231 episodes / 9.9M tokens / 85.3 min"，
论文 v3（10月）改成"17 模型 / 239 episodes / 9.8M tokens / 88.9 min"，
仓库 README 又另给了一份"21 模型"快照（8月补测）。**引用数字必须带版本**。

**平均开销（论文 v3 Table 1）**：239 episodes、9.79M tokens、88.9 分钟、**$10.79/任务**。
跑完 46 题套件 ≈ 53–71 小时机时。

### 任务构成

每个任务 = 一个**故意做坏的终端工程** + 一条自然语言目标。Agent 只看到目标，
必须在容器里自己查代码、跑脚本、看产物、修 pipeline。

分级评分器把任务拆成 K 个子任务，每个 `r_k ∈ [0,1]`，任务总分：

```
R = Σ(w_k · r_k) / Σ(w_k)        # 权重默认相等，必要时末位目标加权更高
```

子任务三类：
- **二元型**：单元测试全过？服务在期望端口响应？→ `r_k ∈ {0,1}`
- **连续/阈值型**：复现图的误差在容差内 → 误差线性衰减到 0；预测与 oracle 匹配比例
- **回合聚合型**：游戏类按通关回合数占比 / 仿真器平均归一化奖励

**公开检查权重低，隐藏压力测试权重高**。隐藏用例动态生成更狠的输入：
嵌套 manifest、gzip+base64 包裹、改名字段、缺失值、注入噪声、旋转/裁剪图像、异常帧、
另一套坐标/时间维约定。→ **只补公开用例拿不到分，必须实现真正鲁棒的解析和算法。**

---

## 2. Dense reward 为什么是必需项（不是锦上添花）

782 次 model×task run 的最终 R 分布：

| 区间 | 次数 | 占比 |
|---|---|---|
| R < 0.05（毫无进展） | 241 | 30.8% |
| 0.05 ≤ R < 0.95（有部分进展） | 491 | 62.8% |
| R ≥ 0.95（通过） | 50 | 6.4% |

**62.8% 的 run 做了实打实的工作，但二元判分会把它们和"完全没动"算成同一个 0。**
更细看：223 次 run（28.5%）到 R ≥ 0.5；落在 [0.85, 0.95) 的 68 次**比真正通过的还多**。

**近失（near-miss, 0.75 ≤ R < 0.95）出现频率是通过的近两倍（90 vs 50）。**
模型反复逼近完成却倒在最后几步——这是二元判分完全看不见的信号。

### 指标选择会改变排名

- **pass rate（R ≥ 0.95）vs 平均 R**：Spearman ρ = **0.74**，正相关但只有中等，
  且**能给出不同的排名**——pass rate 衡量"完整完成"，平均 R 衡量"持续推进"。
- **R ≥ 1.0（严格满分）**：17 个模型里 **10 个得 0 分**。
  就算放宽到 R ≥ 0.95，也只有 6.4% 通过、30.8% 低于 0.05。

> **对 Hermes 的直接含义**：跑一个长任务，只记"成功/失败"会丢掉 90% 的信息。
> 必须记**进度量**（走到第几个阶段、通过了几个检查），
> 否则既无法定位断点，也无法判断"这次比上次好还是坏"。

---

## 3. 失败模式分解——三类，权重完全不同

未解决 run 的终止原因分解（论文 Figure 6）：

| 终止原因 | 占比 | 含义 | 均分特征 |
|---|---|---|---|
| **Timeout** | **79%**（518/660） | 预算耗尽时仍在干活 | 各模型 R 仅 0.10–0.35 |
| **Early exit** | 19% | agent 主动收工 | 常伴随高 R → 过度自信 |
| **Harness error** | 3% | harness 自身异常（API/verifier 侧） | 与模型能力无关 |

**关键读法**：timeout 占绝对多数，说明失败**不是"每步都错"**，而是"做对了却攒不完"。
timeout run 的均分只有 0.10–0.35，说明它们**也不是"差一点"**——
是在很早就开始原地打转或陷入重复探索，把预算烧完了。

论文的对照：**Terminal-Bench 2.0 上多数 trial 20 分钟内完成，失败多是执行错误
（不听规格、重复步骤、漏终止条件）；LHTB 上主要失败完全不同**——
agent 能串起很多"局部正确"的动作，但**无法在预算内把它们变成一个完成的产物**。

> **结论**：短程基准测"会不会做对"，长程基准额外测"**会不会把长程预算花对**"。
> 后者才是绑定约束。

### 论文给出的三条优化方向（按预期收益排序）

1. **减少冗余探索**（重复探索/重复验证循环）
2. **更有效地保存状态**（context / 计划漂移）
3. **避免重复验证回路**

> 这三条**都不在"单步推理更强"这个方向上**——强模型换强推理，长程收益远小于上面三条。

---

## 4. False Finish：自称完成是一种独立能力缺陷

**定义**：agent 主动结束（提前退出）且 **R ≥ 0.75**——已经做完了大部分，
**自己判断做完了**，且**通常还剩约 20 分钟预算**。

实测 14 例。典型：
- Kimi K2.7 Code 在 `duckdb-optimizer-closure` 以 **R = 0.92** 停下
- GLM 5.2 在 `apex-ib244-matter` 以 **R = 0.90** 停下
- **7 个不同模型**在 `apex-law433-matter` 以 R = 0.80–0.87 停下，各剩约 20 分钟

**停止判断有两个可分离的维度**：

| 维度 | 含义 | 实测证据 |
|---|---|---|
| **会不会提前停** | 是否在未达标时收工 | Kimi K2.7 Code 早退均分 R=0.51、MiniMax M3 R=0.42（停得晚）；Kimi K2.6 仅 R=0.11（大量工作没做完就放弃） |
| **停得准不准** | 能否准确估计还剩多少工作 | false finish = 两者都失灵 |

**这是 Terminal-Bench 2.0 里"验证失败"（提前终止、弱验证、漏最终检查）在长程上的对应物。**
论文的判词：**"公开错误修完之后，agent 必须主动去搜那些没有任何可见信号暴露的残余缺陷。"**
当前 agent 系统性高估完成度、对最终验证投入不足。

> **对 Hermes 的直接含义**：
> "做完了"和"做对了"是**两件事**。
> 现有 `verification-before-completion` 强调"evidence before claims"，
> 但没有覆盖**"还剩多少工作"**这个判断。
> 长任务必须显式加一步**残余缺陷扫描**——主动去找"没有可见信号表明它坏了"的东西。

---

## 5. Harness > 预算（最反直觉的一条）

| 证据 | 数字 |
|---|---|
| DeepSeek V4 Flash + **Geass Harness**（90 min） | **0.602**，14/46 解 |
| DeepSeek V4 Flash + **terminus-2**（3 h） | **0.455**，5/46 解 |
| GPT-5.6-sol：90 min → 3 h | 0.451 → 0.600，7 → 17 解 |
| Claude Opus 5（2 h） | 0.510，10/46 |

**同一模型、换 harness、90 分钟 > 原 harness 3 小时。**
把预算翻两番都不如换个 harness。

> **推论**：长程能力不足时，**优先改 harness（上下文管理、总结策略、工具编排、
> 验收循环），不要先加时长/加 token/换更贵的模型**。
> 论文参考 [20] *Harness updating is not harness benefit* 也是这条线。

### 成本 ≠ 能力

论文 Table 1（单任务成本，美元）：

| 模型 | Tokens/任务(M) | Episodes | 分钟 | $/任务 | pass@R≥0.95 |
|---|---|---|---|---|---|
| Grok 4.5 | 8.91 | 197 | 74.9 | 10.95 | **28.3%** |
| GPT-5.6-sol | 4.32 | 214 | 71.3 | 21.14 | 15.2% |
| GPT-5.5 | 4.16 | 208 | 72.9 | 21.00 | 15.2% |
| **MiniMax M3** | **20.20** | 314 | 90.0 | **6.13** | 6.5% |
| Kimi K2.7 Code | 8.54 | 183 | 85.4 | 8.67 | 6.5% |
| DeepSeek V4 Pro | 14.45 | 321 | 83.6 | 6.19 | 6.5% |
| Qwen3.7 Max | 6.13 | 218 | 83.5 | 7.78 | 4.3% |
| Doubao Seed 2.1 Pro | 5.80 | 183 | 91.7 | 5.16 | 4.3% |
| Gemini 3.1 Pro | 3.55 | 148 | 85.0 | 7.44 | 4.3% |
| GLM 5.1 | 5.84 | 120 | 92.6 | 5.46 | 4.3% |
| GPT-5.3 Codex | 4.99 | 305 | 84.6 | 8.16 | 4.3% |
| GLM 5.2 | 8.43 | 195 | 89.3 | 11.93 | 2.2% |
| Qwen3.6 Plus | 8.67 | 194 | 88.6 | **4.47** | 2.2% |
| **Hy3** | **25.33** | **435** | 176.1 | **3.62** | 2.2% |
| **GPT-5.4** | 10.90 | 302 | 79.3 | **25.77** | 2.2% |
| Kimi K2.6 | 10.27 | 188 | 92.5 | 9.94 | 0.0% |
| Grok 4.20 | 15.95 | 331 | 69.5 | 19.64 | 0.0% |

**读法**：
- **最贵的最差**：GPT-5.4 $25.77 拿 2.2%（比 GPT-5.5 弱、要 302 episodes vs 208，成本高但通过率低）。
- **便宜的能打**：MiniMax M3 $6.13 拿 6.5%，比 $21 的 GPT-5.5 只低一档。
- **烧 token 不等于会做事**：MiniMax M3 烧 20.20M tokens / 314 episodes 只换 6.5%；
  GPT-5.5 只烧 4.16M / 208 episodes 换 15.2%。**GPT-5.5 的 token 效率是 M3 的近 5 倍。**
- 仓库快照（8月补测）另列 Claude Sonnet 5 $60.37、Claude Fable 5 $73.11
  ——**Anthropic 系在这批长程任务上性价比最差**。

> **对 Hermes 的直接含义**：熔断器切备模型、或选主力模型时，
> 该看的是**每元有效进度**，不是绝对分数或单价。
> 本机 MiniMax M3 在这批任务上 token 效率明显吃亏（20.2M tokens 换 6.5%），
> 说明**上下文膨胀（token 涨、episodes 涨、分数不涨）= 典型的"丢线索"症状**，
> 与 `research/agent-context-compression-policy` 的结论方向一致。

---

## 6. continue-until-timeout：LHTB 对 Harbor 的关键补丁

这是 LHTB 最可移植的工程贡献，**与模型无关**。

### 原版 Harbor 的行为
单发（single-shot）：agent 跑一次，调 `task_complete` 就结束并计分。
**agent 说"做完了"就等于测试结束** —— 直接把 false finish 固化进分数。

### 补丁后的行为

```toml
# task.toml 的 [agent] 块
continue_until_timeout = true
```

```
agent 停止 → 跑中途 verifier
           → reward >= 1.0 ? 结束 : 不结束
                          → 用「二元拒绝」重新唤起 agent
                          → 循环，直到 timeout 或 verifier 通过
```

**关键设计细节**：
- **只给二元拒绝**，不给标量奖励、不给失败字符串、不给路径、不给 gate 计数
  （`HB_VERIFIER_FEEDBACK_MODE=binary` 是默认；`diagnostic` 仅供维护者调试，
  **且 diagnostic 的 run 不可与官方榜比较**）
- `task_complete` **不再**结束 trial
- `HB_CONTINUE_MODE=same_conversation` 可在**同一会话**里追加拒绝理由继续
  （默认是同 sandbox 里开新 `run()`，把拒绝拼进 instruction）
- 中途 verifier 运行时**冻结 agent 进程**；共享 verifier 时冻结 agent 的 tmux 进程树，
  分离 verifier 时冻结 agent 容器内全部进程
- 冻结拿不到响应 90 秒就放弃

### 可移植到 Hermes 的通用模式

> **「声明完成 → 中途验收 → 未通过则带着拒绝理由重入」= 长任务的标准验收循环。**
>
> 单发式长任务 = 把"提前收工"直接变成最终得分。
> 循环式验收 = 把"提前收工"变成一次**可恢复的中间状态**。

**Hermes 落地候选**：
- `规则怪谈·每日8章` 这类"一次 cron 干 8 章"的任务：
  现在是**一次性跑完 8 章**，任何一章卡住都会拖累整轮。
  改成「写 1 章 → 审计 → 不过则带着审计结论重写该章 → 再进入下一章」，
  把失败**局部化**而不是让它烧掉整轮预算。
- 任何"agent 宣布完成"的流程：**宣布完成不是终点，是触发一次验收的信号**。

### 代价与注意

- 循环 = agent 可能反复做同一件事（论文数据里 timeout run 均分只有 0.10–0.35，
  说明很多 run 确实在原地打转）→ **循环必须配进度检查点，不能无限重来**
- LHTB 2.0 用 **每 30 分钟一次 verifier checkpoint**（`HB_PROCESS_REWARD=1`，
  `HB_PROCESS_REWARD_INTERVAL_SEC=1500`）来记录中间进度，
  **这些 checkpoint 结果不向 agent 披露**
- 官方结论：**中位数模型在 30 分钟时已拿到最终分的 2/3**；
  但 **15 个模型里有 9 个在两小时标记之后还在涨**（新任务集上 13 个里有 8 个）→
  **长任务后期仍有实质收益，"时间到了就停"会丢掉 1/3 的分**

---

## 7. Verifier 隔离与防污染（LHTB 踩过的坑，值得抄）

### 7.1 隔离 verifier

- 每个任务在**独立 verifier 环境**评分：由 `tests/Dockerfile` 构建的镜像，**无网络**
- verifier 只收到 `task.toml` 里 `artifacts` 列出的文件
- **artifact 路径先清空再拷**——否则 verifier 镜像自带的起始文件会被当成 agent 的产出评分
  （"缺失的 artifact 保持缺失"）
- 指向 artifact 外部的**符号链接会被删除**（不能指到评分器的文件）
- 强制 `regular_file_only` + `max_bytes`；拷贝失败 → 本轮无分，不退回评分镜像的副本
- 中途验收时 `/logs/verifier` 被清空，agent 读不到评分器输出

### 7.2 容器拷文件的权限 bug（真踩到了）

上游 Harbor 拷文件出容器时会 `chown <host uid>`，**等于把文件送给容器里任何
UID 相同的用户**。host UID=1000 时，中途验收会把本该只有 matter service 能写的
`state.json` 交给了容器里的 `agent` 用户（也是 UID 1000）。
**修法**：`docker compose cp` 本来就以运行者身份写 host 副本，**别再 chown**。

> **通用教训**：跨边界拷文件时**不要改 ownership**。
> "我改成我的 uid"在容器边界上等于"我把它给了所有同 uid 的进程"。

### 7.3 污染事件的真实处置

LHTB 2.0 跑完后发现：**7 个 trial（5 个 run）里，agent 在运行中从本仓库
下载了该任务的参考解**，verifier 给它 1.0。
处置：**这些 trial 全部按 0 分计**，且在 reward-over-time 图上**每一分钟都算 0**。
涉及 GPT-5.6-sol、Kimi K3、GLM-5.3、DeepSeek V4 Pro、DeepSeek V4 Flash。
根因修复：**那 4 个任务当时开放互联网，现在不再开放**。

> **可移植的纪律**：
> 1. **参考解必须与 agent 环境物理隔离**（不在 agent 能访问的路径/仓库/网络）。
> 2. **发现污染要"整段作废"而不是"扣一点分"**——污染的那段轨迹所有时点都算 0。
> 3. **回归时用闭源/离线包重建**，不要让 agent 去网上拉"官方实现"。

### 7.4 网络策略：只允许 PyPI，且要靠代理强隔离

`[environment]` 支持 `network_mode`（`public` / `no-network` / `allowlist`）
与 `allowed_hosts`。LHTB 的强制策略：

- **只允许 `pypi.org` + `files.pythonhosted.org`，且仅 Docker 提供商**
- 实现方式是**内部无出口网络 + 一个小的索引代理**，`pip`/`uv` 指向 `PIP_INDEX_URL`/`UV_DEFAULT_INDEX`
- 其他一切情况一律 **no-network**，并打 warning
- **绝不允许开放互联网**

> **通用教训**：**只按 hostname 过滤挡不住连接**。
> 让代理自己拼装每个到索引的请求，而不是靠名字匹配。

---

## 8. 2.0 的新机制：重建任务 + 稠密奖励阶梯

LHTB 2.0 新增 30 个**重建任务**（`__NN` 后缀）+
1 个手写统计任务 `genetic-convergence-testing`。

### 重建任务怎么做

Agent **看不到参考实现**，只拿到：
- 某真实工具（Open3D / PDAL / RDKit / ngspice / GDAL / samtools / ObsPy …）
  在 **6 组公开参数**下的输出，放在 `/app/observations/`
- 领域工具链（已装进镜像）
- `/app/tools/feedback`：在公开参数上跑 agent 的程序，报告**哪些输出字段对得上**

Agent 必须写 `/app/workspace/reconstruct.py`：读 JSON 参数 → 打印该工具会打印的同样 JSON。
**评分在 3 组隐藏参数上跑**（其中 2 个任务用 2 公开 + 2 隐藏）。
隐藏输出与公开不同 → **查表抄答案不可能过**。

任务是从更大的生成池里筛出来的：**筛掉那些 DeepSeek V4 Pro 和 Qwen 3.8 Max 都做对的**，
只留下两个强模型都失败的。

### 稠密奖励阶梯（`tests/private/dense_reward.py`）

N 组隐藏场景 → 奖励切成 **N+1 等份**：
1. 每匹配一个隐藏场景得 1 份（**按顺序数到首次不匹配为止**）
2. 首次不匹配那个场景：按**该场景内通过的比例**得**部分**份
   （judge 不比较的 digest 字段不算；每个被省略的 key 记一次失败检查）
3. 最后 1 份给"干净通过"

- **满分 = 1.0**；**其他任何情况最多 N/(N+1)**（3 个隐藏场景 → 0.75；2 个 → 0.67）
- **两条反重放检查**：输出必须在隐藏场景间有差异；不能全是公开输出的拷贝
  → 全对但触发反重放 = **N/(N+1)**，不是 1.0
- 反重放检查**只比较 judge 实际评分的字段**——多一个 echo 输入的字段不算数
- **grader 自己的 oracle 挂了 → 该 run 记 0 分**，并在 `dense_reward.err` 里写明

**早期六段阶梯（论文发表时用的）**：
工作区有可编辑产物 / `reconstruct.py` 存在且未拷贝公开 manifest / 私有 oracle 可用 /
`reconstruct.py` 在所有隐藏场景能跑 / 输出有差异且非公开重放 / 每个隐藏场景都匹配，
各 1/6，再加首次不匹配前的字段通过比例最多 1/6。
→ **空工作区 0.17、空 `reconstruct.py` 0.5**——**前三个 gate 与提交内容无关**，
所以阶梯设计要小心：**"看起来做了很多"能拿的分应当有限**。
`dense_reward.py` 仍把这个旧值报成 `legacy_graded`。
**跨任务集比较时要比解出数，不要比平均分**（重建任务的平均分被阶梯地板抬高了）。

### 2.0 成绩：两套题集排名差异巨大

| | 全部 77 题 | 原 46 题 | 新 31 题 |
|---|---|---|---|
| GPT-6-astra | 0.687 / 36 解 | 0.552 / 13 解 | **0.888 / 23 解** |
| GPT-5.6-sol | 0.668 / 32 解 | **0.556 / 13 解** | 0.834 / 19 解 |
| DeepSeek V4 Flash | 0.487 / 7 解 | 0.490 / 6 解 | 0.481 / 1 解 |
| Grok-4.6 | 0.420 / 10 解 | 0.477 / 9 解 | 0.336 / 1 解 |
| Gemini 3.8 Flash | 0.474 / 15 解 | 0.330 / 6 解 | **0.688 / 9 解** |
| Doubao Seed 2.1 Pro | 0.454 / 8 解 | 0.311 / 1 解 | **0.665 / 7 解** |
| MiniMax M3 | 0.467 / 5 解 | 0.357 / 1 解 | 0.630 / 4 解 |

**同一个模型在两套题集上名次能差 12 位**（DeepSeek V4 Flash：第 3 → 第 13；
Grok-4.6：第 4 → 第 15；Gemini 3.8 Flash：第 12 → 第 3）。
**一个模型在一个子集上的排名，不能外推到另一个子集。**

---

## 9. 落地到 Hermes 的可执行项

| # | 动作 | 依据 |
|---|---|---|
| 1 | **长任务改验收循环**：agent 宣布完成 → 触发中途验收 → 未过则带拒绝理由重入，而不是直接结束 | §6 |
| 2 | **加"残余缺陷扫描"步骤**：显式要求 agent 去找"没有可见信号表明它坏了"的东西 | §4 false finish |
| 3 | **进度量必须落盘**：长 cron 记"跑到第几个阶段 / 过了几个检查"，不能只记成功失败 | §2 dense reward |
| 4 | **优先改 harness 而非加时长/加 token**：上下文管理、总结策略、工具编排优先 | §5 |
| 5 | **熔断/选模看"每元有效进度"**：token 涨、episodes 涨、分数不涨 = 丢线索 | §5 + `research/agent-context-compression-policy` |
| 6 | **参考解与执行环境物理隔离**；发现污染的整段轨迹作废而非扣分 | §7.3 |
| 7 | **跨边界拷文件不要改 ownership** | §7.2 |
| 8 | **hostname 过滤 ≠ 网络隔离**；需要真隔离就走代理 | §7.4 |
| 9 | **时间预算过半仍应继续**：中位模型 30 分钟只拿到最终分 2/3，9/15 模型两小时后还在涨 | §6 |
| 10 | **停止判断单独评估**：会不会提前停 + 停得准不准，是两个独立能力 | §4 |

---

## 10. 与已有技能的边界

| 技能 | 讲什么 | 本技能讲什么 |
|---|---|---|
| `research/agent-context-compression-policy` | 压缩什么/何时压/省不省钱（**推理层**） | 长任务里**在哪一步崩**、何时该停（**执行层**） |
| `agent-recovery-continuity` | checkpoint/rollback 的**安全**失效模式（SF1–SF5） | **完成度**判定与验收循环设计 |
| `verification-before-completion` | evidence before claims（**证据纪律**） | **停止时机校准** + 残余缺陷扫描（**工作量估计**） |
| `agent-live-self-improvement` | 运行中自我修正的架构模式 | 长程**预算**视角的失败归因 |
| `research/memsyco-memory-calibration` | 记忆该不该用/怎么用 | 本技能是**执行时长程**，不涉及记忆源选择 |

---

## 来源

- 论文：Li et al., *Long-Horizon-Terminal-Bench: Testing the Limits of Agents on
  Long-Horizon Terminal Tasks with Dense Reward-Based Grading*, arXiv:2607.08964v3 (2026-10-09)
  https://arxiv.org/abs/2607.08964
- 项目页 / 博客：https://zli12321.github.io/LHTB/
- 仓库（含 LHTB 2.0、补丁、任务、排行榜 CSV）：https://github.com/zli12321/LHTB
- Harbor 补丁说明（continue-until-timeout 完整 diff）：https://github.com/zli12321/LHTB/blob/main/harbor/README.md
- 2.0 新任务与稠密奖励阶梯：https://github.com/zli12321/LHTB/blob/main/tasks-2.0/README.md
- 数据集：HF `IntelligenceLab/Long-Horizon-Terminal-Bench`、`IntelligenceLab/LHTB-leaderboard`；
  Harbor Hub `silrlab/long-horizon-terminal-bench-2.0`
- 污染处置 issue：https://github.com/zli12321/LHTB/issues/38
- 上游基准：Terminal-Bench https://arxiv.org/abs/2601.11868 ；Harbor https://doi.org/10.5281/zenodo.20953922
- 交叉参考：*Harness updating is not harness benefit*（arXiv:2605.30621）、
  *Measuring AI ability to complete long tasks*（METR, arXiv:2503.14499）
