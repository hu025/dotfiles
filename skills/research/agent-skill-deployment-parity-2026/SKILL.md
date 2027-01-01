---
name: agent-skill-deployment-parity-2026
description: "技能部署对等层 — repo/dotfiles 与 runtime/.hermes 之间的三方对账(orig=最后一次下发基线 / config=dotfiles / live=runtime)，检测技能下发漂移、闸门盲区、无损merge残留与同名副本冲突"
trigger: 部署对等 / deployment parity / 技能漂移 / skill drift / sync-skills / dotfiles 同步 / 运行时真相 / 下发闸门 / deploy drift / skill not deployed
version: "1.1"
author: saber
tags: []
related_skills:
  - dotfiles-evolution
  - hermes-skill-library-manager
  - agent-schema-contract-drift-2026
  - agent-config-provenance-2026
  - autonomous-self-improvement
---

# 技能部署对等层 — skill deployment parity

## When to Use

- 改了 `~/dotfiles/skills/` 或 `~/.hermes/skills/` 里的技能，**不确定哪边是新的**
- 跑完 `bin/sync-skills` 后想知道**到底同步了没有、有没有丢内容**
- 要判断某个技能「在运行时生效的那一版」到底来自哪里
- 怀疑「我在 dotfiles 里写的改动运行时看不到」或「运行时改了但 dotfiles 里没有」
- 要给技能同步加门禁 / 要审 `bin/sync-skills` 的改动是否安全

## When NOT to Use

- 技能**正文内容**过时（引用的 URL/版本/接口变了）→ 那是 `agent-schema-contract-drift-2026`
- 要查「这次会话跑的配置是哪一版」→ 那是 `agent-config-provenance-2026`
- 只是要部署一份新技能 → 直接写 `~/.hermes/skills/` 再抄进 dotfiles（见 `dotfiles-evolution`）

---

## 一、核心命题：本机的技能有**三个**状态，不是两个

大多数人只看到两边：`~/dotfiles/skills/`（版本管理副本）和 `~/.hermes/skills/`（运行时真相）。
但这两边**都可能在演化**，而且它们还有**第三个状态——最后一次「已下发」的内容**。

```
base   = 最后一次已下发状态（git 历史里能定位到）
config = ~/dotfiles/skills/<rel>/SKILL.md    ← 期望状态 (desired state)
live   = ~/.hermes/skills/<rel>/SKILL.md     ← 运行时真相 (live state)
```

**这个模型不是我编的**，是 Argo CD / `kubectl apply` 的成熟做法：

- `strategicpatch.CreateThreeWayMergePatch(orig, config, live)`
- `orig` 来自 `kubectl.kubernetes.io/last-applied-configuration` 注解
- `TwoWayDiff`（无 orig 时）= `ThreeWayDiff(config, config, live)` —— **两方 diff 只是三方算法在缺历史时的降级**

rajiv.com 讲技能管理架构那篇说得更直接：

> When both the installed copy and the source have changed, the agent doing the merge
> needs a **common ancestor** — the version they diverged from. Without it, the agent
> diffs two files blind. With it, the agent can retrieve that version from Git and
> compare it with both changed copies.
> **If the recorded version is unavailable, keep the two copies and resolve their
> differences explicitly rather than inventing a base.**

### ★★ base 不是 `git HEAD` —— 这是本课题最容易踩错的一步

**`git HEAD` 是「最后一次提交」，不是「最后一次下发」。**

本机 `~/dotfiles` 的实际情况是：

- 很多技能**在仓库里 commit 了，但没下发到运行时** → 运行时比 HEAD **旧**
- 很多技能**在运行时改了，但没回写仓库** → 运行时比 HEAD **新**

拿 HEAD 当 base，**方向会判反**。实测本机 56 项不一致里，
用 HEAD 当 base 时 35 项全被判成 `RUNTIME_AHEAD`；
换成「git 历史里找内容与 live 相同的那个 commit」+ **祖先关系**判定后，
真实分布是 `RUNTIME_AHEAD 35 / REPO_AHEAD 1 / CONFLICT 0`，
其中 `dotfiles-evolution` 被正确判成 **`REPO_AHEAD`（repo 更新，该下发）**——
用 HEAD 当 base 时它被误判成「runtime 更新，该回写」，**方向完全相反**。

### ★ 方向判定：靠**祖先关系**，不靠大小

```
base = 历史里内容与 live 相同的 commit
  ├─ base 是 config 的祖先 → repo 在下发之后又前进过 → REPO_AHEAD（该下发）
  ├─ config 是 base 的祖先 → live 在下发之后又前进过 → RUNTIME_AHEAD（该回写）
  ├─ 两者互不为祖先       → 两边各自演进，分叉   → CONFLICT（需语义合并）
  └─ config 没有历史 commit（工作区未提交）      → CONFLICT（两边可能都动了）
```

**为什么必须用祖先关系而不是「谁大」**：`dotfiles-evolution` 自己的文档就写了
「行数更多的一方不代表更对」。`live_shrank` 有 7 项，其中
`computer-use` 是上游版本替换（v2.1.0 → v2.2.0，`+36 -309` 行），
**字节数变小但内容是对的**——自动判「退化」会误伤上游升级。

---

## 二、本机实测数据（2027-01-01）

审计脚本：`scripts/skill_parity_audit.py`（只读，退出码恒 0，是审计工具不是门禁）

| 项 | 实测 |
|---|---|
| repo(dotfiles) 技能目录 | **1260** |
| runtime(.hermes) 技能目录 | **1254** |
| 三方不一致（需处理） | **56** |
| ├ `RUNTIME_AHEAD`（live 更新，该回写仓库） | **35** |
| ├ `UNTRACKED_REPO`（repo 有、live 无 → 从未下发） | **14** |
| ├ `UNTRACKED_RUNTIME`（live 有、repo 无 → **下次 sync 会丢**） | **7** |
| └ `REPO_AHEAD`（repo 更新，该下发） | **1**（`dotfiles-evolution`） |
| `CONFLICT` | **0** |

`base_kind` 分布：`live_out_of_band 35`（运行时改动从未回写仓库）、
`history_match 1`（能定位到下发基线）、其余 20 项无 base（repo/live 单边存在）。

### ★ 最关键的一个数字：下发闸门的盲区

`bin/sync-skills` 的下发条件是：

```bash
[ ! -d "$dst" ] || [ "$(find "$src" -name '*.md' -newer "$dst" 2>/dev/null | head -1)" ]
```

即「repo 里的 .md 文件比**目标目录**的 mtime 新」。实测：

| | 数量 |
|---|---|
| 闸门会触发 | **5** |
| 闸门静默跳过 | **51** |
| **`RUNTIME_AHEAD` 中被闸门跳过** | **30 / 35** |

**含义**：35 个「运行时比仓库新」的技能里，**30 个的运行时新内容永远传不回仓库**。
闸门用的是 mtime，而 `shutil.copy2` **保留源文件 mtime**（`dotfiles-evolution` 已记录）——
mtime 在这套镜像机制里**不可信**。

### ★ 漂移方向的两种形态（不能只看大小）

| 方向 | 数量 | 含义 |
|---|---|---|
| `live_grew` | 28 | runtime 比 repo 大 → 通常是新增了知识 |
| `live_shrank` | 7 | runtime 比 repo **小** → **可能是内容退化，也可能是上游版本替换** |
| `same_size_diff_content` | 0 | 字节数相同但内容不同 |

### ★ 无损行级 merge 的残留痕迹

`bin/sync-skills` 的 `rescue_live_only` 用**行级 diff**把 live 独有内容追加回 repo：

| 痕迹 | 数量 |
|---|---|
| 含 `rescued-from-live` 标记的文件 | **1**（`hermes-ops-playbook`） |
| 含**重复二级标题**的文件 | **1**（`agent-engineering/hermes-deep-inspection`，重复 `## 修复后记录到 Todo`） |

实测这个行级 merge 的行为（构造 fixture 跑真 `rescue_live_only` 逻辑）：

```
repo:   ## Rule / shared / OLD LINE: runtime replaced this / tail shared
live:   ## Rule / shared / NEW LINE: runtime replaced this / tail shared / ## Extra section
rescue 后 repo 变成:
        ## Rule / shared / OLD LINE: runtime replaced this / tail shared
        <!-- rescued-from-live -->
        NEW LINE: runtime replaced this
        ## Extra section
```

**内容保住了，但矛盾也留下了**——`OLD` 和 `NEW` 两行同时在文件里。
对「说明改了一句话」的技能，这意味着**同一件事有两个互相矛盾的写法并存**。

### ★ 运行时同名副本（加载冲突）

Hermes 加载时会报 `shares both its name and its path with a different skill in the same skills directory tier`。
实测运行时侧同名副本 **5 组**：`hyperframes`、`blocked-page-recovery`、
`qdrant`、`serving-llms-vllm`（3 处）、`unsloth-axolotl`。

---

## 三、★ 一个差点真实发生的回归（本轮亲历）

本轮给自己要改的两个技能（`dotfiles-evolution` / `hermes-skill-library-manager`）
加交叉引用指针时，做的是「改 runtime → `cp` 回 dotfiles」。

**结果：`dotfiles-evolution` 的 repo 版本比 runtime 版本多 22 行**
（2026-12-31 加的「push 被拦后的 5 项自查清单」），直接 cp 覆盖会**静默丢掉这 22 行**。

这正是本课题描述的失败模式，**而且是在我自己的操作里发生的**。

- 差点被覆盖的那段，正是 `dotfiles-evolution` 用来记录
  「cron 里 `git push` 被拦后该怎么交付给用户」的清单——**丢了它，下次 push 被拦就会漏报状态**。
- 讽刺的是：**`dotfiles-evolution` 的 runtime 版本比 repo 旧**，也就是说
  **runtime 才是落后的一方**——如果当时凭「runtime 是运行时真相」就往 repo 抄，
  就会把旧版本覆盖回去。

> **通用教训：「运行时是真相」只在「运行时是最新」时成立。**
> **动两个都存在且不一致的文件前，先用本审计器判方向，再决定往哪边合。**
> 本课题第一版的分类逻辑就是用 HEAD 当 base，**把这一项判反了**——
> 是实测数字对不上才抓到的，不是靠「我以为 runtime 更新」。

**正确做法**：

```bash
# 先判方向（只读）
python3 ~/.hermes/skills/research/agent-skill-deployment-parity-2026/scripts/skill_parity_audit.py \
  --class REPO_AHEAD
# REPO_AHEAD → 直接下发 repo→runtime（runtime 旧）
# RUNTIME_AHEAD → 回写 runtime→repo，但要逐个语义复核 live_shrank
# CONFLICT → 真三方合并（git merge-file，以 base 为共同祖先）
```

三方合并（真冲突时）：

```bash
cd ~/dotfiles
git show HEAD:skills/<rel>/SKILL.md > /tmp/base.md   # 或历史里定位到的那个 commit
git merge-file -p --diff3 <repo版本> /tmp/base.md <runtime版本>
# 返回码 0=干净合并，1=有冲突标记
```

---

## 四、落地动作

### 1. 跑审计

```bash
python3 ~/.hermes/skills/research/agent-skill-deployment-parity-2026/scripts/skill_parity_audit.py
python3 .../skill_parity_audit.py --json     # 机器可读
python3 .../skill_parity_audit.py --quiet    # 只出分类摘要
python3 .../skill_parity_audit.py --class RUNTIME_AHEAD
```

退出码恒 0 —— 它是审计工具，**读报告**，不要拿退出码当门禁。

### 2. 按分类决定怎么修

| 类 | 含义 | 正确动作 |
|---|---|---|
| `REPO_AHEAD` | repo 在下发之后又前进过 | **安全下发**（repo → runtime） |
| `RUNTIME_AHEAD` + `live_grew` | runtime 新增了知识 | **回写 repo**（runtime → repo 再 commit） |
| `RUNTIME_AHEAD` + `live_shrank` | runtime 变小 | **逐个语义复核**——版本替换还是退化 |
| `CONFLICT` | 两边各自演进 | 三方合并，**不能自动覆盖** |
| `UNTRACKED_RUNTIME` | live 有、repo 无 | 先回写 repo，**否则下次 sync 会丢** |
| `UNTRACKED_REPO` | repo 有、live 无 | 从未下发；要么下发，要么确认废弃 |

### 3. 修 `bin/sync-skills` 的闸门（**建议优先做**）

现在闸门是 mtime-based，**实测漏掉 51/56**。改成**内容哈希**：

```bash
# repo 与 live 的 SKILL.md 内容哈希相同 → 跳过（用 git blob hash，两边一致可比）
sha256sum "$src/SKILL.md" "$dst/SKILL.md" | awk '{print $1}' | uniq | wc -l
```

同时把 `rescue_live_only` 从「行级追加」改成**三方合并**：
base 用「历史里内容与 live 相同的那个 commit」，而不是行数判断。

### 4. 回写 repo 时不要用行级追加

```bash
# 1) 备份
cp ~/.hermes/skills/<rel>/SKILL.md ~/dotfiles/skills/<rel>/SKILL.md
# 2) 复核差异（尤其 live_shrank 的）
# 3) 回读校验
diff <(git show HEAD:skills/<rel>/SKILL.md) ~/.hermes/skills/<rel>/SKILL.md
# 4) commit + push
cd ~/dotfiles && git add -A skills/ && git commit -m "..." && git push origin HEAD
```

**不要**用 `rescue_live_only` 的行级追加去「救」——它会留下矛盾的两份说法。

### 5. 加 provenance 侧车（可选但推荐）

rajiv 的方案给每个已安装技能写一个 `.source.json`：

```json
{
  "source_repo": "github.com/hu025/dotfiles",
  "source_path": "research/agent-skill-deployment-parity-2026/SKILL.md",
  "source_commit": "daeaa9c",
  "installed_at": "2027-01-01T00:00:00Z"
}
```

`source_commit` 就是**显式的 base**，比「猜历史里哪个 commit 对应 live」更可靠
（HEAD 可能在你上次下发之后又前进过）。

---

## 五、负控（审计器自身的验证）

```bash
python3 ~/.hermes/skills/research/agent-skill-deployment-parity-2026/scripts/skill_parity_negative_test.py
```

**30 项断言 / 30 PASS**（本轮实测）。覆盖：

| 组 | 覆盖内容 |
|---|---|
| A | 三方分类七种组合 + 未提交 config / 带外 live 两个边界 |
| B | **中文技能路径 + 中文内容** |
| C | **空输入 / 零命中**（不能 fail-open 报 0） |
| D | **重复项**（运行时同名副本） |
| E | **已知真阳性必须被检出**（「0 发现」必须先自证读到了数据） |
| F | **变异真实数据**（证明审计链路通，而不只是分类逻辑对） |
| G | 闸门判据 == 真实 `find -newer` 行为 |
| H | **通用不变量**（8 条，不针对任何已知 bug） |

### ★ 本轮负控抓到的 4 个真 bug（都是真问题，不是测试写错）

1. **`git ls-tree` 默认把非 ASCII 路径转义成 `\344\270\255...`**
   → 中文技能路径**全部匹配不上** → `head` 永远 `None` → 所有中文技能被误判。
   修法：`git -c core.quotePath=false ls-tree ...`。
   **它伪装成「有 base 但冲突」，看起来像真问题，不是全零**——纯看数字发现不了。

2. **`base_sha` 在 repo 缺失分支未初始化** → `UnboundLocalError` → 审计器直接崩。
   修法：初始化提到所有分支之前。

3. **fixture 把 config 写在 commit 之前** → config 永远 == HEAD →
   `REPO_AHEAD` 和「未提交 config」两个语义都测不出来。
   修法：先落 orig 并 commit，**再**落 config；并新增一个显式 commit config 的用例。

4. **空树 `git commit` 失败**（`nothing to commit`）→ 负控自己崩了。
   修法：`git commit --allow-empty`。

### ★ 还修正了**两处我自己写错的判定**

- H6 原本断言「`RUNTIME_AHEAD` 的 live 必须比 repo 大」。跑真实数据就 FAIL——
  因为真实数据里有 7 个 `live_shrank`。**断言本身错了，不是数据错了。**
  改成「方向必须是三种合法值之一」+ 另加两条（`live_shrank` 的 delta 必须为负、
  `grew + shrunk <= total`），反而**逼出了一个新的观测维度**（漂移方向）。
- 分类逻辑第一版用 `git HEAD` 当 base，**方向判反**（见第三节）。
  改成「历史里定位 base + 祖先关系判方向」后，
  `dotfiles-evolution` 从 `RUNTIME_AHEAD`（回写）纠正为 `REPO_AHEAD`（下发）。

> 通用教训：**断言错了要改断言，不能改数据迁就断言**——
> 但改完要问「这条新断言还能不能抓住真问题」，能，才算修好。

---

## 六、边界与诚实说明

- **本技能只管「部署对等」（谁新、哪边该跟哪边走）**，不管技能**正文内容**对不对。
- `CONFLICT` 类**不自动修**。两边各自演进时，任何自动合并都可能悄悄改错事实。
- `live_shrank` **不等于**退化（见 `computer-use` 的 v2.1.0→v2.2.0 实例），
  必须语义复核；自动判定「退化」会误伤上游版本替换。
- 闸门盲区数字（51/56）会随 `bin/sync-skills` 改动而变，
  引用时要说清是**哪个版本的闸门**测的。
- ★★ **本审计器是自指的**：它统计的「repo 与 runtime 的技能树差异」**包含它自己**。
  实测证据：**部署本技能那一刻，它自己的实测数字就变了**
  （2027-01-01 00:00 轮测得 56 项；`dotfiles-evolution` 下发后变成 55；
  随后新增 `agent-conclusion-replayability-2026` 又回到 56）。
  → **引用本技能的数字时必须说清「这个数字包含审计器自身」**，否则会被当成独立证据。
  → 详见 `research/agent-conclusion-replayability-2026`（自指污染检测 + 结论过期检测）。
- 本机 `dotfiles skills/` 在本轮开工时**有未提交改动**（就是本技能自己），
  所以「config == git HEAD」这个前提**在写新技能的那一轮不成立**——
  审计器把它单列为 `repo_git_skills_dirty` 字段，**不要默认它恒为 False**。
- 本轮**没有**自动修复任何漂移（只审计、不动数据）。第 13、7 项
  （`UNTRACKED_REPO` / `UNTRACKED_RUNTIME`）需要人工决定「下发还是废弃」。

---

## 七、来源

**论文 / 工程实践**
- Argo CD *Diff Strategies* — 三方 diff（live / desired / last-applied-configuration）
  https://argo-cd.readthedocs.io/en/latest/user-guide/diff-strategies/
- GitOps Drift: Why a `kubectl edit` Reverts on Some Fields, Not Others（2026-06-23）—
  `strategicpatch.CreateThreeWayMergePatch(orig, config, live)` 的机制拆解；
  `TwoWayDiff` = `ThreeWayDiff(config, config, live)` 的降级关系
  https://mayurjp.github.io/dev-blog/gitops/declarative-desired-state-three-way-merge-drift/
- Rajiv Pant — *Managing AI agent skills at scale: a three-repo architecture*（2026-03-23）—
  「**common ancestor**」论证 + `.source.json` provenance 格式
  https://rajiv.com/blog/2026/03/23/managing-ai-agent-skills-at-scale-three-repo-architecture/
- arXiv:2607.10113 — *Dynamic Agent Skills: A Lifecycle Survey* —
  log-and-apply 流水线要求「admission-time scanner + 版本存储 + 回滚」
  https://arxiv.org/pdf/2607.10113
- *Skill Drift Is Contract Violation*（arXiv:2605.10990）—— **正文漂移**，与本技能互补不重叠
  （本技能管部署，那篇管内容）

**本机实测**
- 审计脚本：`scripts/skill_parity_audit.py`（只读）
- 负控脚本：`scripts/skill_parity_negative_test.py`（30 项）
- 数据源：`~/dotfiles`（git 历史 + 工作区）、`~/.hermes/skills`
- 相关技能：`dotfiles-evolution`（同步方向/嵌套副本）、`hermes-skill-library-manager`（去重）
