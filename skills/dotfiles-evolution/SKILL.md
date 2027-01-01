---
name: dotfiles-evolution
version: "1.0"
author: self
description: dotfiles 进化仓库管理，技能/脚本同步，GitHub 推送
---

# dotfiles 进化仓库

## 当前状态（2026-09-07）
- 路径：~/dotfiles/，git 管理，已推送 GitHub（hu025/dotfiles）
- 内容：技能分类目录 + 自主进化核心
- 自主进化核心：`~/.hermes/self-improvement/agent_core.py`
- 同步脚本：`~/dotfiles/bin/sync-skills` + `deploy-dotfiles`
- GitHub 远程：git@github.com:hu025/dotfiles.git（SSH，已配置推送）
- 注意：skills/ 目录下如有嵌入式 .git 目录（嵌入式子仓库），commit 前需删除，否则 git add 无法识别

## 目录结构
```
~/dotfiles/
├── bin/               # sync-skills, deploy-dotfiles
├── skills/            # 技能分类（与 ~/.hermes/skills 互为镜像）
├── self-improvement/  # agent_core.py + reports/
└── README.md
```

## 同步方向必须先检测，不能假设

`~/.hermes/skills/` 和 `~/dotfiles/skills/` 两边都可能独立演进（我直接改一边、第三方包安装器写另一边、官方 bundled 同步器又写一遍）。**盲目单向 `cp -r` 会覆盖掉另一边的独有内容。**

```python
import os, hashlib
SKIP = {'.archive','.curator_backups','.hub','.locks','__pycache__'}
def md5(p):
    try: return hashlib.md5(open(p,'rb').read()).hexdigest()
    except: return None
dot, her = os.path.expanduser('~/dotfiles/skills'), os.path.expanduser('~/.hermes/skills')
fresher_her, fresher_dot, only_her = [], [], []
for r, d_, fs in os.walk(her):
    if os.path.relpath(r,her).split(os.sep)[0] in SKIP: continue
    if 'SKILL.md' not in fs: continue
    rel = os.path.relpath(os.path.join(r,'SKILL.md'), her)
    hp, dp = os.path.join(her,rel), os.path.join(dot,rel)
    if not os.path.exists(dp): only_her.append(rel); continue
    if md5(hp) == md5(dp): continue
    (fresher_her if os.path.getsize(hp) > os.path.getsize(dp) else fresher_dot).append(rel)
print(f".hermes 新: {len(fresher_her)}  dotfiles 新: {len(fresher_dot)}  从未入库: {len(only_her)}")
```

### 判断新旧不要用 mtime

`shutil.copy2` **保留源文件的 mtime**。所以“刚从 dotfiles 同步过去”的文件，在 `.hermes` 侧显示的是 dotfiles 侧的旧时间戳——**时间戳被污染，不能用来判断哪边新**。

要判断只能靠内容：

```python
import difflib
a = open(dp, encoding='utf-8', errors='replace').read().splitlines()
b = open(hp, encoding='utf-8', errors='replace').read().splitlines()
d = list(difflib.unified_diff(b, a, lineterm=''))   # base=.hermes, target=dotfiles
add = sum(1 for l in d if l.startswith('+') and not l.startswith('+++'))
rem = sum(1 for l in d if l.startswith('-') and not l.startswith('---'))
```

### 三分法决定怎么做

| 判据 | 处理 |
|---|---|
| `rem == 0` 且 `add > 0` | 对方是纯超集，**可安全单向覆盖** |
| `rem > 0` 且 `add > 0` | 两边各有独有内容，**必须合并**，不能覆盖 |
| 两边说法冲突 | **实测验证哪个对**，不能凭行数或文件大小判断 |

“实测验证”不是修辞：两边对同一个事实给出不同答案时（某工具的能力边界、某命令的正确用法、某配置项是否存在），**去查工具的 tool schema、去读依赖库的源码、去跑一次命令**，而不是选大的那个、选新的那个、或者选听起来更有道理的那个。行数更多的一方不代表更对。

合并时用「两边独有内容都保留」的方式：以较完整的一方为基底，把另一方独有的章节、代码块、警示条目补回去，每项都要能在最终文件里 grep 到。

## 嵌套重复副本：会阻断技能加载

`~/.hermes/skills/` 下存在前后段同名的嵌套副本（`letta/letta`、`mlops/mlops/qdrant`、`self-evolution/self-evolution/self-evolution`）。Hermes 加载时会报 `shares both its name and its path with a different skill in the same skills directory tier`，**其中一个加载不了**。

这类副本不是垃圾——两边各自演进过，**副本可能含正本没有的内容**。删除前逐个校验：

```python
# 副本的实质行（>30字符、非 frontmatter description）是否都能在正本找到
sa = set(x.strip() for x in open(正本).read().split('\n') if len(x.strip()) > 30)
only_b = [x.strip() for x in open(副本).read().split('\n')
          if len(x.strip()) > 30 and x.strip() not in sa and not x.strip().startswith('description:')]
```

`only_b` 为空才可删。非空的先把这些行合并进正本，再删。备份到 `~/.hermes/cache/scratch/`（24h 自动清理），不必长期保留。

删完再扫一遍确认归零：

```python
# 前后段同名的目录
seg = os.path.relpath(r, her).split(os.sep)
if len(seg) >= 2 and seg[-1] == seg[-2]: ...
```

## 新增技能到 dotfiles

直接写到 `~/.hermes/skills/<path>/SKILL.md`（Hermes 立刻能加载），再复制进 `~/dotfiles/skills/<path>/` 入库——**不要反过来**。`~/.hermes/skills/` 是运行时真相，dotfiles 是它的版本管理副本；写错方向会让刚写的技能在下次 bundled 同步时被覆盖。

复制时保留相对路径结构（含 `references/`、`templates/`、`scripts/` 附属目录），不要只拷 SKILL.md。

入库后验证两边一致，再 commit + push：

cd ~/dotfiles && git add -A skills/ && git commit -m "..." && git push origin main

推送后 fetch 回来确认 `origin/main` 的 commit hash 变了，不要只看 push 命令的输出。

### ★ cron 环境下 push 到 main 会被审批守卫拦（2026-12-29 实测）

`git push origin main` 在 **cron 无人值守**场景会被拦：
`BLOCKED: Command writes to a remote repository (git push to main/master (default branch))
but cron jobs run without a user present to approve it.`

**不要重试或换路绕过**（改推 feature branch 再 PR 也算绕路，除非用户明确要）。正确做法：

1. **先看清当前在哪个分支**。`git branch -vv` 显示 `main` 与 `feat/xxx` 并存时，
   `git push`（无参数）推的是**当前分支的上游**，不是 main —— 可能推错地方。
   推送前必须 `git rev-parse --abbrev-ref --symbolic-full-name @{u}` 确认。
2. **累积陷阱**：某些轮次把工作 commit 在 feature 分支上而没推到 main，
   于是 `main` 会**越落越远**。2026-12-29 实测：feature 分支比 origin/main **多 20 个 commit**
   （含前 6 轮的研究技能），而 origin/main 还停在 8 天前。
   → 每次推完都要核对 `git log --oneline origin/main..HEAD` 是否为空。
3. **被拦时的交付方式**：把本地 `main` fast-forward 到最新提交（先确认
   `git merge-base --is-ancestor origin/main main` 再 `git merge --ff-only <branch>`），
   然后**明确告诉用户待在终端执行 `git push origin main`** —— 这是给人看的操作，不是给 cron 跑的。
   本地 main 与 origin/main 差多少个 commit 要一并报出来。

### ★ 自查清单（2026-12-31 复测，仍生效）

被拦后**不要**只报"push 被拦了"，要同时把这 5 项查完并报给用户，否则用户无法判断状态：

```bash
cd ~/dotfiles
git rev-parse --abbrev-ref HEAD                          # 当前分支（必须是 main）
git rev-parse --abbrev-ref --symbolic-full-name @{u}     # 上游（必须是 origin/main）
git merge-base --is-ancestor origin/main main && echo FF-OK   # 可 fast-forward
git rev-list --count origin/main..main                   # 落后几个 commit
git log --oneline origin/main..main                      # 具体是哪几个
```

**实测（2026-12-31 20:20）**：`git push origin main` 被拦后，上述检查确认
当前在 `main`、上游 `origin/main`、可 fast-forward、**领先 1 个 commit**（本轮技能）。
交付时必须把这句原样说给用户：
「本地已 commit，**需要你在终端执行 `git push origin main`**」。

**GitHub 配额提醒**：本机 GitHub 未认证 API 配额是 core=60/小时、
search=10/分钟（见技能 github-pat-management）。cron 轮次里**不要**为了"验证 push 成功"
去调 GitHub API——push 成功与否用上面 5 条 git 命令判定即可，不产生 API 配额消耗。

### 等价预算类主张必须换算后再引用（2026-12-29 踩坑）

论文说"用一半预算达到同样效果"时，**不能直接比两个不同预算下的误差数字**，
必须用该论文自己的标度律（本例 WCE ~ Õ(√(Σσ_i²/B))）换算成等价预算再比：

```
B_uniform_needed = B_ref × (WCE_ref / WCE_candidate)²
```

第一版我直接比 WCE 数值，把"少一半预算还更准"误判成"不满足主张"，得出了 4/8 行的错误结论；
修正后是平均省 1.88×、中位 2.10×。**同时要标口径**：论文的"almost half"是**聚合口径**，
逐行只有 4/8 严格达到 2.0×，引用时不能写成逐行普适。

## deploy-dotfiles 用法
```bash
~/dotfiles/bin/deploy-dotfiles push   # commit + 可选 push
~/dotfiles/bin/deploy-dotfiles sync  # 只同步不 commit
```

## sync-skills 必须就地覆盖，永远不要改回 `cp -r`

`bin/sync-skills` 现为 `mkdir -p "$dst" && cp -a "$src/." "$dst/"`（就地覆盖）。
**不要改回 `cp -r "$src" "$dst"`**：dst 已存在时 cp 把源目录复制*进*同名目标，
每跑一次多套一层，`skills/X/X/` 那几十组嵌套重复就是这么长出来的。
改完跑一次 `sync-skills`，再 `find ~/dotfiles/skills -name SKILL.md | awk -F/ '{print $(NF-1)}' | sort | uniq -d`，
出现重复名即回归。

同步方向单向：dotfiles → `~/.hermes/skills`。所以**删除/改名类清理必须两边同时做**——
只清运行时侧，下次 sync 看到镜像目录在本地缺失，会把刚删的副本原样拷回来
（完整去重流程见 `hermes-skill-library-manager`）。

## 写 SKILL.md 的 frontmatter：YAML 日期必须加引号

`skills_tool.py` 把 frontmatter 的 `metadata` 字典**原样**塞进 `skill_view` 的返回值
（`tools/skills_tool.py:922` → `result["metadata"] = metadata`），然后整体 `json.dumps`。
YAML 里**裸写的日期**（`created: 2026-12-17`）会被 `yaml.safe_load` 解析成
`datetime.date` 对象 → `json.dumps` 抛 `TypeError: Object of type date is not JSON serializable`
→ **整条技能读不出来**（不是只丢 metadata，是整个 skill_view 失败）。

**症状**：技能出现在 `skills_list` 里，但 `skill_view(name)` 返回
`{"success": false, "error": "Object of type date is not JSON serializable"}`。

**修法**：所有日期加引号 → `created: "2026-12-17"`。顶层 `created:`/`updated:`
不受影响（那条路径不塞进 result），但**加引号统一最省事**，不要只修一半。

**排查脚本**（一条命令找出所有同类坏技能，不要只修当前遇到的那一个）：

```python
import os, yaml, datetime
for root in (os.path.expanduser('~/.hermes/skills'), os.path.expanduser('~/dotfiles/skills')):
    for r, d_, fs in os.walk(root):
        if '.archive' in r or '__pycache__' in r or 'SKILL.md' not in fs: continue
        txt = open(os.path.join(r, 'SKILL.md'), encoding='utf-8', errors='replace').read()
        if not txt.startswith('---'): continue
        fm = yaml.safe_load(txt.split('---')[1])
        md = fm.get('metadata') if isinstance(fm, dict) else None
        if isinstance(md, dict):
            for k, v in md.items():
                if isinstance(v, (datetime.date, datetime.datetime)):
                    print(os.path.join(r, 'SKILL.md'), k, v)
```

**每写完一个技能必须自验**：`skill_view(name)` 成功才算落地。只 commit 到 dotfiles
是不够的——`~/dotfiles/skills/` 是版本管理副本，**`~/.hermes/skills/` 才是运行时真相**，
Hermes 只读后者。研究任务经常只写 dotfiles 侧，结果技能永远加载不到。

## 哪些东西永远不入库

| 不传 | 原因 |
|---|---|
| `~/.hermes/config.yaml`、`~/.hermes/.env` | 明文 api_key / access_token / 平台凭据 |
| `state.db`、`sessions/`、`cron/jobs.json` | 运行时数据与会话内容 |
| 技能去重的备份目录、scratch 产物 | 是被删副本本身，git 历史里已有 |
| 含凭据的脚本（登录/短信/token 探测类） | 传上去就是泄露；要备份先脱敏再单独提交 |

用户问「这些记录都上传了吗」时给**清单**而不是一句结论：已入库的列 commit hash +
`git ls-remote origin main` 与本地 HEAD 一致的核对证据；未入库的逐条说明属于上表哪一类。
他要的是可核对的范围，不是「传了」。

## 当 dotfiles 推送到新机器
```bash
git clone https://github.com/hu025/dotfiles.git ~/dotfiles
~/dotfiles/bin/sync-skills  # 同步到 ~/.hermes/skills/
```

## ★ 三方对账（部署对等）入口

本技能只讲**怎么判断两边谁新**；`base(最后一次下发) / config(dotfiles) / live(runtime)` 的
**三方对账 + 下发闸门盲区检测**在 `research/agent-skill-deployment-parity-2026`
（脚本 `scripts/skill_parity_audit.py`，只读）。

实测：本机 56 项三方不一致；`bin/sync-skills` 的 `find -newer` 闸门漏掉 50/56，
其中「运行时比仓库新」的 35 项里有 30 项被静默跳过 → 运行时新内容永远传不回仓库。
**闸门建议改成内容哈希比较**（mtime 在 `shutil.copy2` 保留源 mtime 的镜像机制里不可信）。
