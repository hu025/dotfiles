---
name: agent-edit-intent-execution-2026
description: Use when an agent edits files via patch/write/shell and you need to know whether the edit did what was intended, survived a crash, or was silently rewritten. Covers intent-execution correspondence (hop mutation), crash consistency (atomic vs durable), and scope misuse.
---

# Agent 编辑的意图-执行对应与崩溃一致性（2026 实证基线）

本技能处理一个此前队列完全空白的平面：**agent 对文件的写入，其"发出的调用"与"落到磁盘的字节"之间是否等价，以及断电/崩溃时是否会留下损坏状态**。

与既有技能的分工（刻意不重叠）：

| 已有技能 | 覆盖 | 本技能不覆盖 |
|---|---|---|
| `agent-tool-arg-repair-2026` | 工具参数的**schema** 校验与修复 | 参数正确 ≠ 字节正确；本技能管的是参数落到磁盘后是否还是同一个动作 |
| `agent-observation-fidelity-2026` | 工具**返回**是否有结果/是否被截断 | 本技能管的是**副作用**（写入的文件内容）而非返回值 |
| `agent-roundtrip-equivalence-2026` | 写出再读回的静默损坏 | 本技能管的是**崩溃/中断**下的损坏，而非正常往返 |
| `agent-trace-invariant-2026` | 运行时自身 trace 的不变式 | 本技能管的是**文件内容**在 hop 与崩溃下的不变式 |
| `agent-tool-effect-semantics-2026` | 事务性副作用的语义 | 本技能管的是**文件写路径**这个具体 hop 上的具体失败模式 |

---

## 一、核心概念：意图-执行对应（Intent-Execution Correspondence, IEC）

arXiv:2610.04375（Yang et al., 2026-10-03）定义的性质：

> **IEC**：在工具契约下，被**执行**的动作等同于被**发出**的调用所**指称**的动作。

关键在于"hop"。一次工具调用到达程序要经过若干 hop，任何一个 hop 都可以**在不报错的情况下**改变调用：

```
模型字符串 → 序列化 → 宿主封装 → OS 转发 → 程序解析
```

IEC 论文的实测（47,828 次生产 shell 调用，261 个会话，10 个 harness）：

- Claude Code 的 Bash 工具会改变 **12.0%** 携带代码/转义序列/长文本的调用
- 在**反斜杠被改变**的调用中，**80.7%** 执行了错误动作且**没有任何报错**
- 全部 10 个被测 harness 都会改变调用
- **轨迹式归因把 95.1% 的生产失败归给 LLM**，尽管路径本身造成了其中一半以上
- 路径使"每个通过任务的 token 成本"上升 **2.4 倍**（最高 12.3 倍）
- **一个改变调用的 hop 会遮蔽其后 hop 的改变**：路径上有 2 个此类 hop 时，69 个路径造成的失败中 38 个**只在第一个 hop 被修复后才显现**
- IntAct（在命名 hop 处修复）恢复 **79.2%** 的被改变调用失败

### 论文的可移植设计原则

1. **不要在 hop 上"多加重引号"**。更多引号/转义只是把改变推到下一个解析器。真正的修复是**走一个该 hop 不解析的通道**（源文件 / argv 向量 / stdin / 编码参数）。
2. **由 hop 选择修复方式**。同一个改变在不同 hop 需要不同修法；"给每个参数重新加引号"只修复了 30 个注入故障中的 3 个。
3. **协议必须观测每一 hop 收到了什么**，而不是"读调用 + 读结果"。
4. **修复一个 hop 会揭示后续 hop 的失败**（55.1%），所以修复必须逐 hop 进行并复测。
5. **可拒绝比可修复更好**：无法原样送达就拒绝调用。

---

## 二、崩溃一致性：原子性 ≠ 持久性

arXiv:2612.18011（PromptCrash, 2026-12-11）：

- 在 767 个任务上跨 4 个 benchmark 找到 **185 个崩溃一致性 bug**（Claude Code 与 Codex）
- 单任务最多发起 **1520 万次**文件系统操作
- **近三分之二**的 bug 是**原子性违规**（A1-A4），其余是**顺序违规**（O1-O4）
- 常见模式：**O1** 文件 rename 已持久化但源文件的写没有；**A1** 文件在写新内容前就被截断
- 原因：**Claude Code 的原生编辑工具做原子文件更新，Codex 的 `apply_patch` 就地重写文件**
- 五个"迷思"被逐一推翻：

| 迷思 | 现实 |
|---|---|
| M1 现有崩溃一致性检查工具可直接用于 agent 工作负载 | ALICE/CrashMonkey/ParaCrash **漏掉大部分** bug 且产生大量误报，因为缺少 agent 工作负载语义 |
| M2 把原生文件编辑工具做成原子的就够了 | agent 经常**绕过**内置编辑工具，用自定义脚本、shell 命令、外部工具调用 |
| M3 更强的 LLM 更不容易触发崩溃一致性 bug | 更强的模型执行**更复杂**的写工作流，反而触发**更多** bug |
| M4 文件系统不一致总会导致 agent 任务失败 | 很多不一致影响**非关键文件**，重启后的 agent 可以忽略或重新生成而不掉分 |
| M5 从 checkpoint 恢复能可靠恢复 | checkpoint 只在**工具调用边界**取，无法保证跨多个工具调用的逻辑更新是原子的 → 部分 checkpoint 留下不一致的工作区；**恢复会话本身还会误导 agent 去信任被损坏的文件** |

### 关键区分

- **原子性（atomicity）**：并发读者看到的是"全旧"或"全新"，不会看到半个文件。
- **持久性（durability）**：断电后，新内容真的在盘上。

`os.replace()` 提供前者，**不提供**后者。没有 `fsync(fd)` 前置与 `fsync(dirfd)` 后置时，在**延迟写日志**的文件系统（ext4 `data=writeback`、XFS、btrfs）上断电可能让 rename 持久而**它指向的数据没有**。

---

## 三、本机 Hermes 实测（2026-12-30，hermes-agent v1.1.2）

审计脚本：`scripts/iec_audit.py`（10 项发现）、`scripts/cc_negative_control.py`（7 项负控）、
`scripts/iec_probe.py`（hop 突变探针）、`scripts/patch_ambiguity.py`（patch 歧义）。

### 3.1 已做对的（PASS）

| 项 | 证据 | 对应外部原理 |
|---|---|---|
| **写内容走 stdin 而非 argv** | `operations.py:_atomic_write` → `self._exec(script, stdin_data=content)` | 正是 IEC 论文说的"该 hop 不解析的通道"：shell 不会把模型写的字节当命令再解释一遍 |
| **转义漂移 fail-closed** | `escapes.py:maybe_correct_backslash_doubling` / `AmbiguousEscapeDriftError`：只在纠正后的锚点**确实存在于文件**时才纠正，且当替换串自身带反斜杠、无法区分"故意的"与"漂移的"时**报错拒绝**而非猜测 | IEC 的"可拒绝比可修复更好" |
| **版本化陈旧写阻断** | `tool.py:_file_version / _is_unchanged / _stale_overwrite_blocker / _stale_write_refusal` | 等价于 RevGuard 式的**版本绑定前置条件**：基于版本 N 计算的编辑，若文件在读与写之间变成 N+1 则被拒 |
| **原子 rename** | `native.py:83 os.replace(tmp, target)`；shell 侧 `mktemp -p 同目录` + `mv -f`（同 FS rename） | PromptCrash 的"原子文件更新"做法 |
| **多匹配时报错而非乱选** | 实测：锚点 `return config` 在源文件中出现 2 次 → `fuzzy_find_and_replace` 返回 `match_count=0` + 错误 `Found 2 matches ... Provide more context to make it unique, or use replace_all=True`，并列出 `L10`/`L16` 行号 | CODESTRUCT 所说的 "multiple occurrence" 失败模式**已被本机消除** |
| **`is_already_applied` 保守** | 实测 8/8 符合规格：new 存在且 old 消失 → True；new 短于 8 字符 → False；两者都在 → False；空 new → False | 重复投递应被识别为 no-op 而非重放副作用 |

### 3.2 实测缺口（4 项 GAP）

**GAP-1 `cc-01`：写路径全程无 `fsync`——rename 是原子的但不是持久的**

- 实测证据：对 `~/.hermes/hermes-agent/tools/` 与 `terminal_backends/` 全目录扫描
  `\b(fsync|fdatasync|O_DSYNC|O_SYNC|syncfs)\b`，**命中 0 处**。
- `native.py:atomic_write` 的顺序是 `open(tmp) → write(data) → os.replace(tmp, target)`，
  **既没有** `os.fsync(fd)`（数据落盘）**也没有** `os.fsync(dirfd)`（目录项落盘）。
- shell 路径同样是 `cat > "$tmp"; mv -f "$tmp" "$t"`，无 `sync`。
- 后果：在延迟写日志文件系统上，断电后可能出现**rename 生效但内容为空/陈旧**的文件。
- 现状定性：`native.py` 的 docstring 写的是 "atomically"，这对**原子性**成立，
  但对**持久性**沉默——两者是独立性质，目前只保证其一。

**GAP-2 `cc-02`：shell 写路径同样无 sync**（与 GAP-1 同源，见上）

**GAP-3 `cc-03`：多文件写入不作为整体原子**

一次逻辑更新若跨多个文件，是若干次各自独立的原子 rename。崩溃落在两次之间时，
工作区**在盘上合法但语义不完整**——这正是崩溃一致性文献所称的**原子性违规**。
单个文件安全，**整体不安全**。Hermes 无事务、无暂存区、无日志。

**GAP-4 `cc-04`：删除不可原子、不可撤销**

`delete_file` 直接 unlink。崩溃在一次多文件操作的 unlink 与后续写之间时文件就消失了。
与写不同，unlink **无法做成"原子且可恢复"**：名字已经没了。
Hermes 的恢复设施是**会话级** `/rollback`，不是单次文件操作级——
只有在 checkpoint 早于该 unlink 时才可能找回。

### 3.3 hop 突变探针（`scripts/iec_probe.py`，本机 bash）

Hermes 的 terminal 路径是：`模型字符串 → 守卫 → argv["bash","-c",cmd_string]`，
**bash 就是那个解析 hop**。实测 `local.py` 中：

```
receipt markers: set_x_tracing=False  bash_n_syntax_check=False
                  echoed_command_receipt=False  argv_vector_pass=False
```

→ **Hermes 拿不到 bash 实际解析成了什么**，没有 trace、没有 receipt。

15 个真实 agent 命令形态的探针中，**3 个执行了错误动作且完全没有报错**：

| 场景 | 模型意图 | bash 实际效果 | exit | stderr |
|---|---|---|---|---|
| 未匹配的 glob | 展开 glob / 无匹配应报错 | 把字面量模式原样传给 printf | 0 | 空 |
| 双引号内反斜杠塌缩 | 写入 `a\\b`（两个反斜杠） | 写入 `a\b`（一个反斜杠） | 0 | 空 |
| NUL 字节 | 写入 NUL | NUL 被丢弃 | 0 | 空 |

这正是 IEC 论文里 "the wrong action runs without any reported error" 的本地复现。
**含义**：这类失败在 Hermes 里**不会被 tool 层发现**，只能靠 agent 自己的事后核对
或外部 receipt 发现——而轨迹式归因会把它记到 LLM 头上（论文实测 95.1%）。

### 3.4 负控（`scripts/cc_negative_control.py`，7/7 通过）

审计器本身必须能报出 GAP，否则给出的权威结论不可信。负控做两件事：

- **正向注入**：把 `os.fsync(fd)` + 目录 `fsync` 注入 `native.py` 的**副本**，同一探测器必须翻转为 PASS
  → 证明探测器不是恒假。
- **反向控制**：把 `fsync` 只写进注释 → 正则仍会命中 → 证明**必须用"调用形态"正则**
  （`os.fsync(` / `O_DSYNC` / `syncfs(`）而非"出现即算"，否则一条注释就能消掉这条发现。

**原子性实测**（并发读者 + 30 次 2MB 替换）：

```
56 次并发读，尺寸集合 = {5, 2048500}，torn read = 0
```

→ `os.replace()` 的**原子性成立**（读者只见整文件状态）。缺的只是持久性。

### 3.5 我自己踩的两个坑（测试 bug，不是被测代码 bug）

诚实记录，因为它们说明"实测"这一步本身需要负控：

1. **`"seed\n"` 是 5 字节不是 4**。第一版负控把旧文件长度硬编码成 4，
   于是"读到旧文件"被误判成"torn read"，负控报 FAIL。
   修法：`OLD_LEN = len(OLD_CONTENT)`——**测量，不要手数**。
2. **测试里的 `'line two\\n'` 是"反斜杠+n"两字符，不是换行**。
   `is_already_applied` 返回 False 是**正确**的（new 确实不在 content 里），
   但我一度以为它是假阴性。修法：显式 `NL = "\n"`。

两个坑都说明：**审计脚本自己会骗人**，必须对审计器做负控，否则"0 命中"可能只是探测器的 bug。

---

## 四、可落地的建议（按性价比排序）

### A. 给 `atomic_write` 加持久性（改动最小，收益最直接）

```python
# native.py:atomic_write 内，os.replace 之前与之后
with open(fd, "wb") as fh:
    fh.write(data)
    fh.flush()
    os.fsync(fh.fileno())          # 数据落盘
os.replace(tmp, target)
dfd = os.open(parent, os.O_RDONLY)
try:
    os.fsync(dfd)                  # 目录项落盘
finally:
    os.close(dfd)
```

注意：父目录 `fsync` 是**必须**的——只 fsync 文件不 fsync 目录，
rename 本身在断电后可能"没发生"（文件还在旧状态）。
代价是每次写多 1-2 次系统调用，本机可忽略。

**取舍**：`fsync` 每次写都做会拖慢高频写（例如把 state.db 之类的热文件写路径也带上）。
若嫌贵，可对**非热路径**（用户文件、配置、产物）默认 fsync，
对热路径提供 `HERMES_FSYNC=off` 逃生阀。**但默认必须是开**——
崩溃一致性是"沉默的"，只有出事那天才知道。

### B. 给 terminal 加 hop receipt（可选，成本较高）

在 `_run_bash` 里让 bash 自报它解析成了什么，两种廉价做法：

- `bash -n` 只查语法，不查语义；
- 让命令先经 `set -x` 写入 `BASH_XTRACEFD` 指定的 fd，把**展开后**的命令行留档，
  再与模型发出的原串比对，差异即 hop 突变。

代价是每条命令多一次写。折中：**只在命令含转义字符/长文本/代码片段时**开 receipt
（正好对应 IEC 论文测到的 12.0% 高危子集）。

### C. 修一次"整文件覆盖"式的范围误用

arXiv:2607.21674 的 "format misuse" 机制：agent 正确诊断出一行修复，
却用整文件替换实现（该文案例：把 271 行文件整体覆盖，只为改一行）。
Hermes 的 `write_file` 允许整文件重写，**没有对"整文件重写 vs 局部编辑"的意图约束**。

可落地的一条：写路径记录"本文件最近一次是通过 `patch` 局部编辑还是通过 `write_file` 整文件重写"，
若同一文件先被 patch 局部改过、随后又被整文件重写，且新内容**没有**包含刚才 patch 的结果，
则**拒绝**并提示"你正在用整文件重写覆盖掉刚才的局部修改"。
这是 RevGuard "staged patch 会改动无关文件 / 删掉引用"的最小可移植形态。

### D. 多文件编辑用暂存区 + 一次性提交

把 `patch` 里对多个文件的操作改为：先全部写入 `.hermes-staging/`，
全部成功后原子地逐个 `os.replace` 到目标；任一失败则整体放弃并清理暂存区。
这能把 GAP-3 从"部分提交"降为"全有或全无"（仍有崩溃窗口，但窗口极小）。

### E. 删除改为可回收

`delete_file` 改为 `os.replace(target, .hermes-trash/<uuid>)`（同 FS rename，原子），
保留 N 天后清理。这样 unlink 变成 rename，崩溃后仍可恢复。

---

## 五、判定规则（写给以后的我）

1. **原子 ≠ 持久**。看到 `os.replace` 就下"写是安全的"结论是错的；
   必须单独检查 `fsync`。这两个词在文档里混用会掩盖真实缺口。
2. **"没报错"不等于"做对了"**。本机实测 3/15 的 hop 突变场景 exit=0 且 stderr 为空。
   任何"无错误即成功"的假设都要被证伪一次。
3. **多文件操作不是原子的**。单个文件安全不代表这组操作安全。
4. **删除不可撤销**（除非改成 rename 到回收区）。
5. **审计器必须做负控**：注入式正向对照 + 反向控制（注释里的关键词不能算数）。
   没有负控的"0 命中"结论不可信。
6. **测量，不要手数**。字节数、行数、计数一律从工具取。

---

## 六、来源

- arXiv:2610.04375 — *Do Tool Calls Execute as Intended? Measuring and Repairing
  Intent-Execution Correspondence in LLM Agents* (2026-10-03)。
  https://arxiv.org/abs/2610.04375
  代码：https://github.com/GLEAM-Lab/intact-bash-mod
- arXiv:2612.18011 — *Promptly Crashed: Systematic Crash Consistency Testing for LLM Agents*
  (2026-12-11)。https://arxiv.org/pdf/2612.18011v1
- arXiv:2604.05407 — *CODESTRUCT: Code Agents over Structured Action Spaces* (ACL 2026)。
  https://arxiv.org/pdf/2604.05407v2
- arXiv:2607.21674 — *Output Format x Model Identity: Interaction Effects in
  Single-Round Coding Agent Performance* (2026-07-23)。https://arxiv.org/abs/2607.21674
- arXiv:2608.13867 — *Engineering Reliable Coding Agents: Evaluating and Operating the
  System Around the Model* (2026-08-14)。https://arxiv.org/pdf/2608.13867
- arXiv:2611.40161 — *RevGuard: Transactional, Version-Bound Contracts for LLM Document Editing*。
  https://arxiv.org/abs/2611.40161
- arXiv:2605.12270 — *Characterizing the Failure Modes of LLMs in Resolving Real-World GitHub Issues*。
  https://arxiv.org/pdf/2605.12270

## 七、本技能脚本

| 脚本 | 作用 | 负控 |
|---|---|---|
| `scripts/iec_audit.py` | 10 项发现：IEC 5 项 + 崩溃一致性 5 项；含活体行为探针 | 见下 |
| `scripts/cc_negative_control.py` | 审计器的正向注入 + 反向控制 + 并发读原子性实测（7 断言） | 自身即负控 |
| `scripts/iec_probe.py` | bash hop 突变探针（15 形态）+ receipt 缺失检查 + 3 个静默错误动作 | — |
| `scripts/patch_ambiguity.py` | patch 多匹配/范围误用/已应用判定的实测 | — |
| `scripts/already_applied_retest.py` | `is_already_applied` 8 方向判定（`already_applied_retest.py`） | — |
