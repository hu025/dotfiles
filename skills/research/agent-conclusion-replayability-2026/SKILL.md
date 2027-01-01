---
name: agent-conclusion-replayability-2026
description: "结论可复现性层 — agent 把实测结论写进 SKILL.md/台账后，系统一变结论就过期却没人报警。四个检测面：自指污染(审计器测到了自己)/过期数字(重跑对不上)/双台账分叉/不可复现结论。Use when writing 本机实测数字 into a skill, or when a skill's recorded numbers may be stale."
trigger: 结论过期 / 数字对不上 / 重跑不一致 / 自指污染 / observer effect / 观测者效应 / 自我参照测量 / 台账分叉 / 不可复现 / not reproducible / replayability / stale number / self-referential audit / measurement drift / 结论不再复现 / 数字失效
version: "1.0"
author: saber
tags: [agent, audit, measurement, reproducibility, observer-effect, self-referential, skill-quality, cron, verification]
related_skills:
  - agent-oracle-strength-2026
  - agent-proxy-gaming-2026
  - agent-termination-gate-2026
  - agent-skill-deployment-parity-2026
  - agent-config-provenance-2026
  - autonomous-self-improvement
---

# 结论可复现性层 — conclusion replayability

## When to Use

- 你要在技能里写「本机实测 XX 项」「负控 N/N PASS」这类**具体数字**时
- 怀疑某个技能写下的实测数字已经**过期**，但没人报警
- 写的审计器/门禁**会测到它自己**（扫描 skills 树、写进 skills 树、统计自己所在的目录）
- 发现同一件事在两个地方记了**不一样的数字**（SKILL.md vs 台账）

## When NOT to Use

- 纯文献综述（不涉及本机数字）—— 那是 `agent-proxy-gaming-2026` / `agent-oracle-strength-2026` 的地盘
- 技能正文内容对不对（那是另一件事，本技能只管**结论还能不能复现**）

## 与既有技能的分工

| 技能 | 测什么 | 层级 |
|---|---|---|
| `agent-termination-gate-2026` | agent 有没有在目标验证完成后才停 | 被判定对象 |
| `agent-oracle-strength-2026` | 判定器自己有没有判别力（断言强度/自比较/退出码） | 判定器 |
| `agent-proxy-gaming-2026` | agent 有没有在刷代理指标（造 Δ） | 被判定对象 |
| `agent-config-provenance-2026` | 这行为到底是哪一版配置产生的 | 溯源 |
| **本技能** | **已写下的结论还能不能复现；测量有没有污染自己** | **结论的时效性** |

前四项都不回答一个问题：**「你在技能里写的那个数字，现在还是真的吗？」**

---

## 一、核心问题：结论会过期，但没人报警

agent 做完一轮研究，会把结论写进两个地方：

- `SKILL.md` —— 给人看的
- `~/.hermes/self-improvement/research_queue.json` —— 给机器看的台账

写完就**冻结**了。但**系统会变**：技能被部署、闸门被改、配置被调、别的技能被加进来。

于是三件事同时发生，且**没有任何机制会告诉你**：

1. SKILL.md 里的「实测 56 项不一致」已经变成 55 了
2. 台账里记的负控计数（28/28）和 SKILL.md 里的（30/30）**对不上**
3. 读技能的人（包括下一轮的 agent）会把过期数字**当真**

这不是「文档没更新」这种软问题 —— 它会让后续所有基于该数字的决策建立在陈旧事实上。

### ★ 本机实测的真事（2027-01-01）

本轮研究的主题来自收口时的一次**意外发现**：

`agent-skill-deployment-parity-2026` 那个技能，**它自己的实测数字在它部署上线后就不再成立了**：

| | SKILL.md 写的 | 重跑脚本的实际输出 |
|---|---|---|
| 三方不一致 | 56 | **55** |
| 闸门会触发 | 6 | **5** |

**原因就是它自己**：它统计的是「repo 与 runtime 的技能树差异」，
而**把它自己部署到 runtime 那一刻，就改变了它要测的那棵树**（`dotfiles-evolution`
从「repo 更新」变成「两边一致」，少了一项差异）。

→ **审计器一旦进入自己的作用域，它的数字就开始漂移。**
→ 这不是 bug，是**测量的自指性**（observer effect）的直接体现。

---

## 二、四个检测面

脚本：`scripts/conclusion_replay_audit.py`（只读，退出码恒 0 —— 它是审计工具，不是门禁）

### A. `SELF_REFERENTIAL` — 审计器测到了自己

**判据（两个条件必须同时成立）**：
1. 脚本里出现指向 skills / research 根的**真实路径常量**（用 AST 抽，**不看 docstring**）
2. 脚本会**遍历**那个根（`rglob` / `glob` / `walk` / `iterdir`）

只有路径常量不够（可能只是打印一句）；只有遍历也不够（可能遍历别的目录）。

**为什么必须用 AST**：静态分类器不能用字符串匹配代码里的散文。
实测第一版用正则扫全文，把 docstring 里写的 `"skills"` 也算成路径常量
→ **21 条 finding 里全是噪声**，证据栏打印的是散文片段。

**实测本机：14 个技能的审计脚本作用域包含自己所在的技能目录。**

### B. `STALE_NUMBER` — 写死的数字不再复现

**判据**：SKILL.md 里写死的实测数字 ≠ 现在重跑该脚本的实际输出。

**归属判定用「行内就近归属」，不用行级正则，也不用全文档就近**：

| 方案 | 实测结果 |
|---|---|
| 行级正则 `指标名[^0-9]{0,30}(\d+)` | **漏**表格形态 `\| \`RUNTIME_AHEAD\` \| **35** \|` |
| 全文档最近别名 | **吸进 20+ 个噪声值**（年份、URL 编号、行数、章节号） |
| **行内最近别名**（本技能采用） | ✅ 只收同一行、方向兼容、且非比率的数字 |

**判据必须区分「计数」和「比率」**：`RUNTIME_AHEAD 中被跳过 : 30/35` 里
30 和 35 是分子分母，**不是指标计数**；`真实分布是 RUNTIME_AHEAD 35 / REPO_AHEAD 1 / CONFLICT 0`
里 1 属于 REPO_AHEAD、0 属于 CONFLICT，**都不属于 RUNTIME_AHEAD**。

### C. `LEDGER_DISAGREEMENT` — 双台账分叉

同一个技能的负控计数，在 `SKILL.md` 和 `research_queue.json` 里不一致。
两份台账一旦分叉，就**不知道该信哪份** —— 而这比"数字过期"更麻烦，
因为过期至少还有唯一真相，分叉连真相都丢了。

**实测本机：1 例（SKILL.md=30/30 vs queue=28/28）。**

### D. `UNREPLAYABLE` — 结论根本不可复现

声称「本机实测」，但**既没有脚本、也没记可重跑的命令**。
这类结论**无法判断它是否还成立** —— 因为根本没有能重跑的东西。

**实测本机：12 个技能**（含 `kv-cache-compaction-2026`、`tool-call-uplift-gating`、
`uplift-rag`、`rag-eval-validity-composition` 等）。

---

## 三、本机实测数据（2027-01-01）

审计脚本：`scripts/conclusion_replay_audit.py`

| 项 | 实测 |
|---|---|
| research 技能目录 | **138** |
| finding 总数 | **29** |
| ├ `SELF_REFERENTIAL`（审计器测到了自己） | **14** |
| ├ `UNREPLAYABLE`（有结论但不可复现） | **12** |
| ├ `STALE_NUMBER`（数字不再复现） | **2** |
| └ `LEDGER_DISAGREEMENT`（双台账分叉） | **1** |

**两个 `STALE_NUMBER` 都是真问题**（逐条查证过，不是假阳性）：
`三方不一致 claimed=56 actual=55`、`闸门会触发 claimed=6 actual=5`。

**一个必须说清的边界**：这 14 个 `SELF_REFERENTIAL` **不是 14 个 bug**。
自指本身**不一定是错** —— 一个统计全部技能树的审计器，本来就该统计到自己。
它真正的代价是：**它的数字不能被当作"独立于该技能自身变化"的证据**。
引用这类审计器的数字时，必须说清「这个数字包含了审计器自己」。

---

## 四、落地方法

### 写「本机实测」数字时的硬规则

1. **数字必须能从脚本重跑得到** → 在 SKILL.md 里贴出**重跑命令**
   ```bash
   python3 ~/.hermes/skills/research/<x>/scripts/<audit>.py
   ```
2. **数字旁边标测量日期 + 被测系统版本**（闸门/配置变了数字就会变）
3. **结论进两个台账时，同步写**（SKILL.md 与 research_queue.json）——
   否则就会出现 C 类的分叉
4. **审计器自己进作用域时，说明「这个数字含审计器自身」**

### 什么时候该重跑

- 改过 `bin/sync-skills` / 闸门 / 配置 → 受影响的审计数字**全部作废**
- 部署/新增/删除技能 → 统计技能树的审计数字作废
- **不要相信「上轮写下的数字」**，要么重跑，要么标「截至 <日期>，未复验」

### 跑审计

```bash
# 全部（默认）
python3 ~/.hermes/skills/research/agent-conclusion-replayability-2026/scripts/conclusion_replay_audit.py

# 机器可读
python3 .../conclusion_replay_audit.py --json

# 负控（改任何规则前先跑）
python3 .../conclusion_replay_negative_test.py
```

---

## 五、负控（`scripts/conclusion_replay_negative_test.py`，31 项）

**四层验收，缺一层都算没验**：

| 层 | 验什么 | 典型断言 |
|---|---|---|
| A 分类逻辑 | 构造正例/反例 | 自指脚本必报、非自指不报、docstring 里的 `skills` 不触发 |
| B 假阳性防御 | 专测已知坑 | 比率行不得读成计数、过期表格行仍要报、空输入优雅退出、坏 JSON 被容忍、中文名不崩 |
| C 链路通 | 真实安装 + 变异 | 真实安装跑出非零 finding、**已知真件必须被检出**、变异真实数据后 finding 跟随变化、还原后回到基线 |
| D 通用不变量 | 不针对任何已知 bug | 分类计数之和 == 总数、`claimed ≠ actual`、同一 (class,skill,metric) 不重复、**审计器必须是只读的**（跑完文件树不变） |

### ★ 本轮负控抓到的 3 个真问题（都是真 bug，不是测试写错）

1. **行级正则漏表格形态** —— `| \`RUNTIME_AHEAD\` | **9** |` 匹配不到
   → 改成行内就近归属。
2. **全文档就近归属过度收集** —— 改成「全文档最近别名」后，`claimed` 集从 1 个膨胀到
   **20+ 个噪声值**（年份 2026/2027、URL 里的 23、`\344\270\255` 里的 270/344、行数 22）
   → 收紧到「**同一行内**的最近别名」。
3. **fixture 与真实脚本输出格式不一致** —— 我造的 fixture 打印 `RUNTIME_AHEAD : 3`（带冒号），
   真实脚本打印 `RUNTIME_AHEAD        35`（无冒号）→ **指标正则匹配不上**，
   负控 B2 报 FAIL。
   → **★ 这条是最值钱的一条：fixture 必须照抄真实脚本的输出格式，否则负控在验一个不存在的问题。**
   → 修法：指标正则容忍冒号有无（`:?`）。

### ★ 负控抓到「我自己写的断言」的错

C7（还原后回到基线）第一版断言的是「finding 条数不变」，
但变异会**改变 claimed 的取值**，条数不变但内容变 —— 条数相等不能证明还原干净。
→ 改成断言「还原后 claimed 集合回到基线」。

> **通用教训：审计器要证伪自己，需要「构造反例」+「变异真实数据」两层。**
> 构造反例只能证明分类逻辑对；变异真实数据才能证明链路通。
> 而**已知真件必须被检出**这一条，是唯一能证明「我读到了数据」的断言 ——
> 没有它，「0 finding」和「审计器没干活」长得一模一样。

---

## 六、设计准则（要建这类审计时照抄）

1. **静态分类器不能用字符串匹配代码里的散文** → 用 AST，只看真正的常量与调用
2. **「取时刻」和「算时长」在同行看不出区别，在作用域里才分得清**
   → 数字归属要做**作用域内**的分析，不是行级正则
3. **比率的分子分母不是计数** → 别名/计数分离
4. **一次改动可能修好假阳性、也可能引入漏报** → 必须正反两路都验
5. **只读性要用文件树快照证明**（跑前跑后比对），不能口头声明
6. **「0 finding」永远要先自证「我读到了数据」** → 负控里必须有「已知真件必须被检出」

---

## 七、边界与诚实说明

- 本技能**只管结论的时效性**，不管结论**内容**对不对。
- **自指 ≠ bug**：14 个 `SELF_REFERENTIAL` 里大部分是合理的全局统计。
  真正的代价是「数字不能被当作独立于自身变化的证据」，而不是「审计器坏了」。
- `STALE_NUMBER` 的判定**依赖该技能的脚本仍能跑**。脚本被删/改名/改输出格式，
  审计器会**静默地不再检查它** —— 这是已知缺口，当前未覆盖。
- `UNREPLAYABLE` 是**低危**：12 个技能里有些是纯综述类（提到「实测」只是举例），
  属于**边界判断**，不是硬缺陷。
- 本轮**没有**自动修复任何过期数字（只审计、不动数据）。
  唯一实际改动的是被收口的 `agent-skill-deployment-parity-2026`（数字已按当前实况更正）。

---

## 来源

**论文**

- arXiv:2607.25152 —— *When Do Agent Loops Mistake Stagnation for Progress?*（progress mirage：
  agent 自评在 54 轮里全部声称有进步，实测 56% 的 delta ≤ 0；最强的 in-band judge
  仍接受 44% 的真实退化、拒绝 38% 的真实改进 → **判定器接地在哪儿，比判定器强不强更决定成败**）
- arXiv:2610.27610 —— *Auditing the Product, Not the Recursion*（114 篇 RSI 研究全文本编码：
  仅 22% 复跑循环 ≥2 次、仅 4/26 用「相同起点 + 相同预算」比较前后 improver；
  Proposition 2 给出「审计与开发共用系统性错误」时的增益偏差下界）
- KDD 2026 Eval Workshop —— *ReflexBench*（observer-participant failure mode：
  四类评估不可靠 —— world-shift / actor adaptation / **evidence contamination** / benchmark exposure；
  9 模型 720 条响应，观测深度加深平均退化 ≈ −0.44）
- arXiv:2612.23467 —— *FalseLead*（研究记录审计：Opus 平均只找回 38.9% 的参考问题，
  **漏掉近三分之二**「记录里其实有足够证据可识别」的错误）
- arXiv:2607.04419 —— *Agent Step Value*（同一批冻结轨迹，换评分通道就翻转符号：
  rationale-conditioned 下均值 −2.335，direct one-token 下 +4.033；
  → **数字除了依赖被测系统，还依赖你用哪条通道测**）

**本机实测**

- `scripts/conclusion_replay_audit.py`（29 findings / 138 技能）
- `scripts/conclusion_replay_negative_test.py`（**31 PASS / 0 FAIL**）

**相关技能**

`agent-oracle-strength-2026` / `agent-proxy-gaming-2026` / `agent-termination-gate-2026` /
`agent-skill-deployment-parity-2026` / `agent-config-provenance-2026`
