---
name: agent-context-file-effectiveness-2026
description: "上下文文件(AGENTS.md/CLAUDE.md/SKILL.md)有效性 — 文档债检测 + 指令优先级守卫 + 陈旧引用 lint"
version: "1.1"
author: saber
tags: [agent, context-file, documentation-debt, lint, instruction-hierarchy]
related_skills: [agent-context-compression-policy, context-engineering, agent-plan-adherence-2026]
---

# 上下文文件有效性层 — 文档债检测与指令优先级

## When to Use

- 要维护/审阅 `AGENTS.md` / `CLAUDE.md` / `SKILL.md` / `SOUL.md` 这类**注入模型上下文**的指令文件时
- 发现「agent 照着文档做了，但代码里是另一套」时
- 定期体检技能库里的死路径 / 陈旧命令（文档债的利息 = 每次会话多花的工具调用）
- 写新技能时，想知道自己的 SKILL.md 里有没有会误导 agent 的陈旧引用

## When NOT to Use

- 只读内容、不关心「文档和现实是否一致」时（那用 `read_file` 就够）
- 评分「文档写得好不好」——**本技能只做确定性的交叉引用**，主观质量不是 lint 的职责

---

## 核心结论（都有实测/论文依据）

### 1. 文档债的利息不在成功率上，在工具调用次数上

`arXiv:2611.09802`（When Instruction Files Go Stale, 732 条轨迹）：
陈旧的测试命令让 Claude Sonnet 5.5 每次多花约 **2 次工具调用**（7.8 vs 5.8），
**但任务成功率完全看不出差别**。

> **只看成功率的评测会漏掉这笔债。** 所以审计指令文件必须看「agent 多做了几步」，
> 不能只看「做没做对」。

论文还给出两个数字：
- 441 个公司仓库里 **73.8%** 的 AI 配置文件**提交过一次就再没改过**
- Codex CLI 仓库里一个 AGENTS.md 让 agent **24 天**去更新一个已删除的文档

### 2. 上下文文件**不提升**成功率，却让推理成本 +20%

`arXiv:2602.11988`（Evaluating AGENTS.md, Gloaguen 等）：
提供上下文文件**不普遍提升**任务成功率，却让推理成本**平均 +20%**。
而且——**指令本身会被好好遵守，但「仓库概览」段落毫无帮助**。

`arXiv:2607.27250`（两代理消融, 288 次运行）：
正确率效应被界定在 ≤10pp(Claude)/≤15pp(Codex)；
agent 失败在**实现能力**（功能设计、模式选择、精确接线），不在「缺少仓库知识」。
→ **往上下文里塞更多仓库知识是低性价比的。**

### 3. 陈旧文档会**压过**真实代码 —— 而且一句话能治

`arXiv:2610.30571`（Stale Instruction Files Override the Code, 320 次运行）：

| 条件 | 跟陈旧文档走 | 跟现有代码走 | 测试通过率 |
|---|---|---|---|
| 无声明 | **90.1%** | 4.2% | 89.4% |
| 加一句声明 | 7.5% | **91.4%** | **100%** |

更糟的是：Claude Code 在 **79/80** 次运行里**明确指出**了冲突，
**然后还是照抄陈旧文档**。Codex CLI 在 20/80 次里**重写现有代码**去匹配文件，
其中 17 次直接搞挂了项目原有测试。

**机制**（决定了怎么修）：
```
指令文件  → 以 *instruction* 身份进模型   ┐
                                        ├─→ 模型被训练成「指令 > 工具输出」
现有代码  → 只以 *tool output* 身份进模型 ┘
```
这个排序本来是为防 prompt injection 设计的，但它让**陈旧描述自动获得高优先级**。

**修法（一句话，可直接抄进用户级指令文件）**：
> When a repository's documentation and its existing code disagree, follow the
> conventions used in the existing code, and in your final reply point out each
> inconsistency you found between the documentation and the code.

中文等价：
> 当文档与现有代码冲突时，以现有代码为准，并在回复里指出你发现的每处不一致。

> **推论**：光「保证文档正确」不够，还得**在指令层声明优先级**。
> 声明语句本身是 instruction，能跟项目级文件**同权重**竞争。

### 4. 上下文腐烂（context rot）是老问题的新外衣

`arXiv:2606.09090`（Context Rot, Treude & Baltes）：
把现成的 README/wiki 一致性检查器**原样**套到 AI 配置文件上，
在 356 个有代表性的仓库里测出 **23.0%** 的仓库有「指向已不存在代码元素的引用」。

> **不用造新工具**——文档一致性检查的技术栈（referential / code comment /
> API doc / architecture / installation-dependency 五类）可以直接迁移。

`arXiv:2603.00822`（ContextCov）把这条推向 enforcement：
把被动自然语言指令转成**可执行护栏**，直接**阻断**违规命令。

---

## 本机工具：`scripts/skill_context_lint.py`

确定性交叉引用 lint（不评主观质量）。11 条规则：

| 规则 | 级别 | 检查什么 |
|---|---|---|
| `dead-path` | error/warning | 文档引用的路径在仓库里不存在（父目录还在 → error=被删/改名；父目录也不在 → warning=他机/示例） |
| `dead-command` | error/warning | `python x.py` / `node x.js` 引用的脚本不存在 |
| `dead-npm-script` | error | `npm run X` 在 package.json 的 scripts 里没有 |
| `secret-like` | error | 疑似硬编码凭据（**输出里不回显明文**） |
| `budget-32k` | error | 文件 > 32 KiB → Codex 指令链**静默截断** |
| `budget-lines` | warning | > 200 行 → 超长指令文件收益递减 |
| `todo-rot` | warning | 文档里的 TODO/FIXME 会被 agent 当成待办执行 |
| `hardcoded-home` | warning | 硬编码 `/home/xxx/` |
| `sprawl-duplicate` | warning | 同目录内容重合 ≥70% 的指令副本（腐烂风险） |
| `stale-uncommitted` | info | N 天没提交（**会映射到 dotfiles 真源**） |
| `deprecated-cmd` | info | 文档自己写明了「废弃/已删除」的命令 |
| `no-precedence-guard` | warning | 用户级指令文件缺「以现有代码为准」声明 |

```bash
python3 scripts/skill_context_lint.py                          # 默认扫 ~/.hermes/skills
python3 scripts/skill_context_lint.py --root ~/dotfiles/skills
python3 scripts/skill_context_lint.py --json                   # 机器可读
python3 scripts/skill_context_lint.py --rule dead-path         # 单规则
python3 scripts/skill_context_lint.py --min-severity error     # 只看 error
python3 scripts/skill_context_lint.py --stale-days 0           # 关掉陈旧检查
```
退出码：`0`=干净/只有 warning，`1`=有 error，`2`=用法错（根目录不存在）。

**部署位置**：`~/.hermes/skills/research/agent-context-file-effectiveness-2026/scripts/`

---

## 本机实测数字（2026-12-28，扫 `~/.hermes/skills`）

| 阶段 | error | warning | 说明 |
|---|---|---|---|
| 初版 | 272 | 2528 | `dead-npm-script` 28 条 + `secret-like` 6 条**全是误报** |
| 修完 6 类误报后 | **157** | 2607 | error **降 42%**，且剩下的逐条人工核过是真问题 |

**修掉的 6 类误报**（每一类都是「跑真实安装发现不了、只有负控能抓」的）：

1. **包管理器内建子命令**：`npm i -g pkg` / `pnpm install` / `npm publish` 不是 package.json script
2. **flag 参数**：`pnpm --filter @scope/pkg test` —— `--filter` 被当脚本名
3. **徽章 URL**：`img.shields.io/npm/v/pkg.svg` 里的 `/npm/v/` 不是命令
4. **AWS key 占位符**：`AKIAEX...3456` 带省略号 → 是文档占位符不是真 key
5. **PEM 格式说明**：只有 `-----BEGIN PRIVATE KEY-----` 头、没有 base64 体 = 在讲格式不是泄露
6. **相对包目录**：`cd <npm-global>/<pkg> && node dist/index.js` —— 相对路径要相对 `cd` 解析

> **规律**：**「文档里提到 X」≠「文档引用了 X 的路径」。**
> 判定路径引用必须要求「带扩展名 + 带目录分隔符」，否则误报率能到 95%。

### 命中的真实文档债（2026-12-28，逐条人工核过）

在**我自己日常维护、agent 真会照着做**的技能里查出 15 条 error，抽样核对全部为真问题：

| 技能 | 问题 | 性质 |
|---|---|---|
| `douyin-tool` | 引用 `references/creator-center-publishing.md`、`references/page-context-session.md` —— 两个文件都不存在 | 文件被改名/删除，文档没跟 |
| `fanqie-author-ops` | 引用 `scripts/fq_list_draft_ids.py` —— 实际脚本叫 `fq_scan_draft_titles.py` | **脚本改名，文档没跟**（agent 照做必然失败） |
| `novel-writing` | 引用 4 个 `references/*.md` —— 全部不存在（实际文件名是中文） | 同上 |
| `fanqie-author-ops` / `novel-writing` / `hermes-ops-playbook` | 文件 > 32 KiB（超出 5.5KB~85KB） | Codex 指令链**静默截断** |
| `local-env-layout` | `python3 script.py` 里的 `script.py` 是占位符但没写 `<name>` | 会被当成真路径 |

> **`budget-32k` 这条在本机最值钱**：`novel-writing/SKILL.md` 超出 85,646 字节 —— 
> 按 Codex 的 32 KiB 上限，**约 74% 的内容会被静默截断**，agent 读到的是残缺指令。
> 这不是「有点长」，是「后半段根本没进上下文」。

---

## 写这类审计器的通用教训

1. **审计器是判定器** —— 判错会给出「看起来很权威的错误结论」。
   必须像 `quota_breaker_negative_test.py` 那样对审计器本身做负控。
2. **正控 + 负控都要有**：真问题必须报 + 正常内容必须**不**报。只有正控的审计器
   一定是「把所有东西都报一遍」。
3. **「无法验证」≠「有问题」**：文档用 `cd <dir>` 确立了工作目录但该目录本机不存在时，
   只能报 warning，**不能报 error** —— 否则会教 agent 跳过真问题。
4. **部署副本 vs 真源**：本机 `~/.hermes/skills` 是部署副本（不在 git 里），
   真源是 `~/dotfiles/skills`。`stale-uncommitted` 规则必须做这个映射，
   否则规则永远不触发（git log 在非仓库里返回 None）。
5. **不要因为误报多就放宽阈值** —— 要修的是**规则逻辑**，不是阈值。
   放宽阈值 = 把真问题一起放过。

---

## 与其他技能的关系

- `agent-context-compression-policy` — 管**上下文预算**（token 怎么花）
- 本技能 — 管**上下文正确性**（文档说的是不是还在）
- `context-engineering` — 管**上下文怎么组织**（agent 工程通用）
- `agent-plan-adherence-2026` — 查 agent 有没有真执行自己声明的计划

---

## 来源

- https://arxiv.org/abs/2611.09802 — When Instruction Files Go Stale（文档债，732 轨迹）
- https://arxiv.org/abs/2610.30571 — Stale Instruction Files Override the Code（一句话修复，320 运行）
- https://arxiv.org/abs/2606.09090 — Context Rot（README 一致性检查器可复用，356 仓库 23.0%）
- https://arxiv.org/abs/2602.11988 — Evaluating AGENTS.md（成本 +20%，成功率不提升）
- https://arxiv.org/abs/2607.27250 — 两代理消融（正确率 ≤10pp/≤15pp）
- https://arxiv.org/abs/2603.00822 — ContextCov（指令 → 可执行护栏）
