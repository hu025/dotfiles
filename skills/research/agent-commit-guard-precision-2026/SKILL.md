---
name: agent-commit-guard-precision-2026
description: 提交门禁精度层 —— agent 写外部状态时，「陈旧」不等于「不安全」。版本守卫 vs 谓词守卫的过度拦截审计与本机 Hermes 实测
version: "1.0"
author: saber
created: "2026-12-31"
metadata:
  paper: "arXiv:2609.29522"
  related_papers: "arXiv:2606.17182 / 2608.02645 / 2612.02524 / 2606.15376 / 2602.14849 / 2608.18092"
tags: [agent-runtime, concurrency, safety, guardrails]
related_skills:
  - agent-edit-intent-execution-2026
  - agent-tool-effect-semantics-2026
  - agent-resource-fencing-2026
  - agent-observation-fidelity-2026
---

# 提交门禁精度层（Commit-Guard Precision）

## When to Use

- 审计任何「agent 写外部状态前要检查陈旧性」的机制（read-before-write 门禁、乐观并发、版本校验）
- 设计或评审 commit guard 时
- 看到「陈旧就拒绝」的实现时 —— 先问一句：**这个拒绝是必要的吗？**
- agent 反复被同一个写入门禁拒绝、而 agent 认为内容没变时

## When NOT to Use

- 只是单次读文件再写文件、没有并发写者的场景（无 race 可谈）
- 需要「宁可错杀」的合规场景（此时过度拦截是**设计意图**，不是缺陷）

---

## 核心命题（arXiv:2609.29522，已核实真实论文）

**「状态变了」不等于「这个动作不安全」。**

论文把状态变化分成三类：

| 类别 | 含义 | 该不该拦 |
|---|---|---|
| **invalidating race** | 变化破坏了本次动作声明的安全谓词 | **必须拦** |
| **predicate-preserving race** | 变了，但本次动作的谓词仍然成立 | 不该拦（拦了是假拒绝） |
| **irrelevant race** | 与本次动作完全无关的变化 | 不该拦 |

三种守卫的对比，以及论文在 PostgreSQL 基准上量到的**误拦率**（benign race 上）：

| 守卫 | 做法 | 论文实测误拦率 |
|---|---|---|
| `G_e` global-epoch | 任何状态变化都拦 | **100%** |
| `G_v` read-set version | 读过的资源版本前进就拦 | **80%** |
| `G_p` commit predicate | **重新求值安全谓词 `P(u,s)` 本身** | **0%** |

论文的两条设计结论：
1. **把新鲜度令牌绑定到运行时观测**（runtime-held version）—— 不要用模型「以为」的版本。
2. **在效果真正发生的那一点上显式表达安全条件**（represent safety conditions at the point where the effect is applied）。

论文另一条容易被忽略的量化结果：
> 用**模型预期的版本**做校验，会在 4.9% 的重放决策上**放行不安全的写入**；
> 而**运行时持有的版本**守卫在同样重放下**零漏放**。

★ 也就是说：**「更严格的守卫」不等于「更安全的守卫」**。用模型自己记的版本号，
既可能误拦（benign race），也可能漏放（版本记错时）。

---

## ★ 作用域前提：陈旧是否安全是**相对作用域**而言的

这是本机实测踩到并修正的一个关键点，论文原文也强调 `row-local` 作用域。

- **whole-file 作用域**（`write_file` 整文件覆盖）：安全谓词是「我读到的内容仍是当前内容」。
  任何**内容**变化都会让「写回我的旧副本」丢失外部改动 → 对整文件作用域就是 **invalidating**。
- **row-local / 字段级作用域**（`patch` 改一行）：谓词只覆盖那一行。
  别处变了 → **predicate-preserving**，不该拦。

→ **讨论「陈旧是否安全」必须先说清效果作用域**，否则 benign/validating 的二分没有意义。
本机第一版场景表就把「外部改了内容」误标成 benign，被自己写的负控抓出来后才修正。

---

## 本机实测：Hermes 的写入门禁是 G_v（版本守卫）

**审计对象**：`~/.hermes/hermes-agent/tools/builtin/files/`
- `state.py` → `FileLedger.decide()`（判定核心）
- `guards.py` → `_stale_overwrite_blocker()`（write_file 的入口）
- `tracking.py` → `_file_version()`（版本快照：`(dev, ino, size, mtime_ns, ctime_ns, sha256)`）

**静态判定（AST 解析，非字符串匹配）**：
`decide()` 里存在 `view.version != current_version` 的版本元组相等比较，
而**没有任何**内容摘要级谓词调用（`version_sha256` / `known_sha256` / `sha256` 都不在 decide 路径上）
→ **判定为 `G_v`（read-set version guard），置信度 high**。

**动态实测（跑真安装的 `FileLedger.decide()`）**：

| 场景 | race 类型 | 现状 G_v | 应当 | 判定 |
|---|---|---|---|---|
| B1 自己刚写过，再写同内容 | benign | 放行 | 放行 | OK |
| B2 `touch`（内容字节相同，只有 mtime 变） | irrelevant | **拦截 CHANGED** | 放行 | **误拦** |
| B3 内容相同，只有 size/元数据变 | benign | **拦截 CHANGED** | 放行 | **误拦** |
| I1 外部改了内容（whole-file 作用域） | invalidating | 拦截 CHANGED | 拦截 | OK |
| I2 兄弟 subagent 在读之后写了同文件 | invalidating | 拦截 SIBLING_WROTE | 拦截 | OK |

**结果：误拦 2/3（67%）、漏放 0/2（0%）** —— 与论文的 G_v=80% 误拦量级一致，
且**零漏放**（安全底线没破）。

**真实文件系统复验**（不是合成数据）：
```
touch 一个内容完全不变的文件
  → sha256 相同?  True
  → version 元组相同?  False          ← 只有 mtime 变了
  → 现状 decide -> CHANGED            ← 误拦
  → 谓词判定   -> 放行
真改内容
  → sha256 相同?  False
  → 现状 decide -> Refusal.CHANGED     ← 正确拦
```

---

## ★ 可行性已经确认：谓词守卫在本机**改得动**，而且不牺牲安全

**关键事实**：Hermes 的 Version 令牌**本来就携带内容 sha256**
（`version_from_snapshot()` 拼成 `dev:ino:size:mtime_ns:ctime_ns:sha256`，
`version_sha256()` 能把它取回来），且 `known_sha256()` 这套机制**已经存在**并在 patch 路径上使用。

也就是说：**「内容有没有变」在决策点已经可求值**，只是 `decide()` 目前只比较**整个元组**
（含 mtime/size），没有单独比较 sha256。

**原型实测**（`predicate_guard_prototype.py`，不改 Hermes 源码，只复刻判定逻辑）：
在 `decide()` 的「版本变了」那一处改用 sha256 比较，其余语义（兄弟写过 / 未读过 /
分页视图 / 盲 patch）逐字沿用原版：

| 指标 | 现状 G_v | 原型 G_p | 论文 G_p |
|---|---|---|---|
| benign 误拦率 | **67%** | **0%** | 0% |
| invalidating 漏放率 | 0% | **0%** | 0% |

→ **误拦 67% → 0%，漏放保持 0%**。谓词守卫在本机既更准、又不更不安全。

### 真正要改源码时的落点（未实施，供后续）

`tools/builtin/files/state.py` 的 `FileLedger.decide()`，把：

```python
if view.version != UNKNOWN and view.version != current_version:
    return (Refusal.CHANGED, ...)
```

改为「先比 sha256，相同则跳过 CHANGED 判定」：

```python
if view.version != UNKNOWN and view.version != current_version:
    old_sha = version_sha256(view.version)
    new_sha = version_sha256(current_version)
    if old_sha is None or new_sha is None or old_sha != new_sha:
        return (Refusal.CHANGED, ...)
```

⚠️ 改源码前必须注意：
- `Version` 为 `UNKNOWN`（空串）时 `version_sha256()` 返回 `None` → 必须 **fail-closed**（继续拦），不能 fail-open。
- SQLite 文件走 `UNKNOWN`（hashing 会释放本进程自己的锁，见 `tool.py` 的注释与 #162877）→ 天然仍走原路径。
- 改完必须跑 `~/.hermes/skills/research/agent-commit-guard-precision-2026/scripts/` 下的负控，
  且**必须新增一条「UNKNOWN 版本仍然拦截」的反例**。

---

## 脚本

| 脚本 | 作用 |
|---|---|
| `scripts/commit_guard_precision_audit.py` | 静态分类（AST）+ 动态实测（跑真安装 decide），输出误拦/漏放率 |
| `scripts/predicate_guard_prototype.py` | 谓词守卫原型：G_v vs G_p 精度对照 + 安全性回归 |
| `scripts/commit_guard_precision_negative_test.py` | 负控：32 项断言（构造反例 + 变异测试 + 空转不变量） |

运行（需要 Hermes 自己的 venv，系统 python3 没有对应依赖）：
```bash
~/.hermes/hermes-agent/.venv/bin/python ~/.hermes/skills/research/agent-commit-guard-precision-2026/scripts/commit_guard_precision_audit.py
~/.hermes/hermes-agent/.venv/bin/python ~/.hermes/skills/research/agent-commit-guard-precision-2026/scripts/predicate_guard_prototype.py
~/.hermes/hermes-agent/.venv/bin/python ~/.hermes/skills/research/agent-commit-guard-precision-2026/scripts/commit_guard_precision_negative_test.py
```

---

## ★ 写这类审计器时踩到的三个坑（都是负控逼出来的）

### 坑 1：monkeypatch 打公开方法，可能根本进不到判定路径

第一版原型用 `ledger.view_of = patched` 想改判定，结果**两个方案跑出完全相同的数字**。
原因：`FileLedger.decide()` 读的是内部字典 `self._views.get(...)`，**不经过 `view_of()`**。
补丁打在公开方法上，内部路径根本不经过它。

> **通用教训：「两个方案数字完全相同、零差异」是「改动是空转」的最强信号。**
> 见到就查，别急着写「这个改动没用」的结论 —— 我差点就得出这个假结论。
> 现在负控里有一条**通用不变量**兜住它：
> 「原型的误拦率必须**严格低于**现状」+「两组数字不得完全相同」。

### 坑 2：必须分清 oracle 和 observation

负控最初断言「现状 G_v 的判定必须符合 oracle」——**这条断言本身是错的**。
现状在 benign 场景上拦下，**正是本课题要报的 finding**，不是 bug。
连报 2 个 FAIL 时，先怀疑断言，而不是先怀疑被测代码。

> **通用教训：三个量必须分开命名 ——**
> `expect_block`（oracle，正确实现应该怎样）、
> `cur_blocked`（现状实际怎样）、
> `pred_blocked`（原型实际怎样）。
> oracle 校验打**原型**；现状只用来断言「确实存在差异」。
> 否则会把「被测代码如实暴露问题」误判成「被测代码有 bug」。

### 坑 3：分类器不能靠字符串匹配代码里的散文

第一版静态分类用 `'content' in decide_src` 判断「有没有内容级谓词」，
结果 `decide()` 的**拒绝消息文案**里就有 "content"（`"...has not seen its full current content"`）→ **假阳性**，
把 G_v 误判成 G_p。

修法：用 **AST** 解析，只看**真正的函数调用**（`version_sha256` / `known_sha256` / `sha256`），
不看字符串常量。字符串里的词不是判据。

---

## 与既有技能的分工

| 技能 | 管什么 | 与本技能的边界 |
|---|---|---|
| `agent-edit-intent-execution-2026` | 被执行动作 == 被发出调用所指称动作（IEC）、原子性 vs 持久性 | 管「做的是不是说的那件事」；本技能管「该不该做」 |
| `agent-tool-effect-semantics-2026` | 工具调用的效果语义、exactly-once | 管工具层；本技能管**门禁层**的判定精度 |
| `agent-resource-fencing-2026` | 跨 job 共享资源的围栏租约 | 管资源互斥；本技能管**同一资源上的陈旧性判定是否过度** |
| `agent-observation-fidelity-2026` | 「无结果」vs「工具失败/截断」 | 管观测；本技能管**观测过期后的动作准入** |

**本技能的核心增量**：把「陈旧 → 拒绝」这个直觉拆成
「**这个变化是否破坏了本次动作的谓词**」，并给出可测量的精度指标（误拦率 / 漏放率），
而不是只问「有没有检测到变化」。

---

## 论文引用（全部已用 web_extract 逐条核实为真实论文）

| arXiv | 标题要点 | 与本技能的关系 |
|---|---|---|
| **2609.29522** | Stale Does Not Mean Unsafe — 提交门禁精度；G_e/G_v/G_p 三守卫对比；benign race 上误拦 100%/80%/0% | **主论文** |
| 2606.17182 | 多 agent 并发异常的 TLA+ 形式化：stale-generation / phantom-tool / causal-cascade / tool-effect reordering | 异常分类法 |
| 2608.02645 | Verified Tool Calls：postcondition 校验 + verify-before-retry + 幂等键 | 后置条件验证 |
| 2612.02524 | Safe Continuation：operational ambiguity 形式化 + 责任边界观 | 上位框架 |
| 2606.15376 | CoAgent / MTPO：单调轨迹前序、补偿与多版本读 | 并发控制运行时 |
| 2602.14849 | Atomix：progress-aware transactions、scope-on-read、abort-on-stale | 事务化提交 |
| 2608.18092 | 立场论文：MAS 失败本质上是并发控制问题 | 问题定位 |

⚠️ 引用纪律：**两篇不同论文可能同名**（12-30 那轮就踩到过两篇同名 DriftBench）——
本表所有 ID 均已逐条 `web_extract` 核实存在，引用时**必须带 arXiv ID**。

---

## 通用教训（超出本课题）

> **「检测到变化」与「这个变化让动作不安全」是两个不同的判据。**
> 前者是版本比较，一行代码；后者是谓词求值，需要想清楚效果作用域。
> 绝大多数「先检查再写」的防护都只做了前者，于是把大量**本来安全的动作**拦掉。
>
> 更进一步：**守卫越严 ≠ 越安全**。用模型自己记的版本号做校验，
> 既会误拦 benign race（论文：80%），也会漏放（论文：4.9%）。
> 正确做法是：**令牌由运行时持有**（不是模型推断），**谓词在效果点求值**（不是提前猜）。
>
> 最后：任何「守卫拒绝了动作」的机制，都应该**能被度量**——
> 误拦率和漏放率是两个都要报的数。只报一个就是在隐藏另一半。
