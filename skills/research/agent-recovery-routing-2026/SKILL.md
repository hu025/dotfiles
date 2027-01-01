---
name: agent-recovery-routing-2026
description: 恢复动作路由层 —— agent 工具失败后是否按失败类型选择不同恢复策略。Use when auditing failure recovery, recovery routing, tool failure handling, or when an agent keeps failing the same way. 六动作分类法 + 诚实的失败分母。
triggers:
  - 恢复动作路由
  - recovery routing
  - 工具失败处理
  - tool failure
  - 失败后策略
  - 反复失败同一件事
  - retry / replan / local repair 分类
version: "2.0"
author: saber
related_skills:
  - agent-observation-fidelity-2026
  - agent-interrupt-truthfulness-2026
  - agent-plan-adherence-2026
---

# 恢复动作路由层（Recovery-Action Routing）

## When to Use

- 想知道 agent 工具失败后**是不是在用同一招**（盲目重试 vs 换策略）
- 想统计「失败后应该重试 / 应该改工具 / 应该重新规划」的比例
- 怀疑某个 cron job 在**反复失败但从不告警**（静默退出）
- 做恢复策略的 A/B 或路由层设计

## When NOT to Use

- 只是想知道「有没有报错」—— 用 `agent-observation-fidelity-2026`
- 审计工具观测保真度（空结果 vs 工具失败 vs 截断）—— 那是另一个平面

## 核心模型

论文 **arXiv:2612.09291 "Trace Triage: Learning to Route Recovery for Failed Agent Executions"**
（2026-12-06，Bharath/FahimIslam 等；代码 https://github.com/FahimIslam731/TraceTriage ）

六动作分类法（论文 Table 1）：

| Action | 机制 | 适用条件 |
|---|---|---|
| LOCAL_REPAIR | 改一步 | 局部错误（一个算错的值、一个错参数、一个错的条件判断） |
| RETRY | 重采样 | 随机性/格式失误/瞬时不稳定，方法本身是对的 |
| REPLAN | 换策略 | 计划或路径根本错了，局部改救不回来 |
| RETRIEVE_MORE | 补证据 | 缺外部信息，推理没问题但事实没拿到 |
| TOOL_FIX | 修工具用法 | 工具选错、参数格式错、工具执行错（不是推理错） |
| ESCALATE | 交人 | 模糊 / 无法验证 / 不安全自动处理 |

论文的核心主张：**现有恢复机制都是「单一策略一刀切」**（Self-Refine 总是重写、Reflexion 总是反思、local-repair 总是局部改），而失败并不都是同一类，所以需要一个在恢复机制之上的**路由层**。
论文数字：1,212 条失败轨迹（GSM8K/MBPP/SealQA Hard/MedBrowseComp），human-label 路由 45.1%，经验 oracle 54.9%。

## ★ 最重要的一件事：诚实的失败分母

**工具失败只有在「agent 随后又发起了另一次工具调用」时才算一次「路由决策」。**
如果失败是这一轮的最后事件（轮次被截断 / session 结束 / cron 输出了 `[SILENT]`），
agent **根本没有选择过恢复动作**。

把这两件事混在一起，会把 ESCALATE 虚抬到 ~52%，产出一个「自信但毫无意义」的数字。

所以本审计器报**两个总体**：

- **A. routing decisions** —— 失败后又发起了另一次工具调用（分类法的分母）。ESCALATE 在此按构造为 0。
- **B. terminal failures** —— 失败后没有后续工具调用。**按「这一轮为什么结束」再分桶**，因为「没有路由发生」和「agent 选择了停下」是两个不同的事实：
  - `STOPPED_WITH_MESSAGE` —— agent 给了最终文本
  - `STOPPED_SILENT` —— cron 输出了 `[SILENT]` / 空响应
  - `STOPPED_TRUNCATED` —— 轮次被外部事件截断

## 证据面

`~/.hermes/state.db` 的 `messages` 表（assistant 行带 `tool_calls`，tool 行带结果）。
**不是 agent 自述，不是 cron 产物 markdown。**

`tool_name` 用三段关联解析：`assistant.tool_calls[].call_id` → `messages.tool_call_id` → `function.name`。
（`tool_name` 列在大量行是 NULL。）

## ★ 本机实测数字（2027-01-01，修完 7 个 bug 后）

```
tool failures total          : 2794
excluded (interrupted turn)  : 52
A. routing decisions          : 1203  (43.06%)
B. terminal (no further call) : 1539  (55.08%)

A. 恢复动作分布（仅 routing decisions）
  LOCAL_REPAIR     11.14%  (134)
  RETRY             0.25%  (3)
  REPLAN           19.53%  (235)
  RETRIEVE_MORE    10.22%  (123)
  TOOL_FIX         58.85%  (708)
  ESCALATE          0.00%  (0)
  distinct actions used : 5 / 6
  dominant action       : TOOL_FIX (58.85%)
  routing Herfindahl    : 0.4074

B. 这一轮为什么结束（而不是路由）
  STOPPED_WITH_MESSAGE      70  (4.5%)
  STOPPED_SILENT          1458  (94.7%)
  STOPPED_TRUNCATED         11  (0.7%)
  STOPPED_UNKNOWN            0  (0.0%)

failure kinds
  UNCLASSIFIED    2169
  TRANSIENT         81
  DETERMINISTIC    492
  INTERRUPTED       52

action mix by failure kind
  UNCLASSIFIED    TOOL_FIX=63.06%  REPLAN=16.61%  LOCAL_REPAIR=11.31%
  TRANSIENT       TOOL_FIX=62.03%  REPLAN=21.52%  LOCAL_REPAIR=10.13%
  DETERMINISTIC   TOOL_FIX=46.08%  REPLAN=27.30%  RETRIEVE_MORE=15.36%
```

### ★ 三个可直接行动的结论

**1. 恢复是「看失败类型」的吗？部分是。**
DETERMINISTIC 失败 → RETRIEVE_MORE 15.36%（vs UNCLASSIFIED 隐含值 ~3%）、REPLAN 27.30%（最高）、
TOOL_FIX 降到 46.08%（最低）。**说明 agent 确实能区分「确定性墙」和「别的失败」**。
但 TRANSIENT 失败（超时/429/重置）的 TOOL_FIX 仍有 62.03%、RETRY 只有 0.25%
—— **对瞬时失败几乎从不重试，而是改工具**。这是最该修的一处：
论文说「瞬时失败最适合简单重试」，本机是反过来的。

**2. HERFINDahl 0.4074 说明路由「不算单一」，但也不算多样。**
6 个动作用了 5 个（ESCALATE 按构造为 0），没有退化成「一招通吃」。
但 TOOL_FIX 独占 58.85%，且 UNCLASSIFIED（信息不足的失败）占了 78% 的分母，
所以这个分布**只在「agent 看得出失败原因」的那 22% 上可信**。

**3. ★★ 最大的发现：cron job 失败后静默退出，用户永远收不到告警。**
`STOPPED_SILENT` 1458 次 = 所有 terminal failure 的 94.7%，集中在 **5 个历史 cron job**：

| job id | 静默次数 |
|---|---|
| cron_06052cc70f98 | 822 |
| cron_eca49cc2c52a | 450 |
| cron_4ba9762a9ca2 | 137 |
| cron_cbc85b65a53a | 45 |
| cron_2af98e3c2b28 | 4 |

**全部 856 次「空输出失败」都是同一条命令**：
```
test -f ~/.hermes/cron/output/etf_alert.txt && cat ~/.hermes/cron/output/etf_alert.txt
```
`test -f` 在**文件不存在时返回 exit 1** —— 这是**正常语义，不是故障**。
但每一条都被计为「工具失败」，agent 随后输出 `[SILENT]`，于是：

> **一个 ETF 告警文件不存在 → 被当成工具失败 → agent 静默 → 用户收不到任何告警 → 连续 856 次。**

这 5 个 job 在 2026-07-16 后已从 `jobs.json` 删除，**该具体问题已不活跃**。
但**模式仍然通用**：`test -f X && cat X` / `[ -f X ] && cat X` 是 cron 里极常见的写法，
只要 X 不存在就会产生「假失败 → 静默」。**审计任何 cron job 的失败率时，必须先排除这类
「退出码非零但语义正常」的分支**，否则会把正常情况算成故障率。

**近期仍有 920 次空输出失败（跨 903 个 session，2025-12 之后）**，量级远小于历史峰值，
说明该模式主要来自已删除的 job。

## ★ 七个真 bug（首版数字全错，全是负控和交叉核对逼出来的）

首版输出「看起来很干净很权威」，实际错了七处。**每一处都会改变结论数字。**

| # | Bug | 症状 | 修法 |
|---|---|---|---|
| 1 | **重复证据行** | state.db 有 **2,180 个 tool_call_id 带 2-3 行**（2,551 extra rows，id 间隔 2 占 3737/4731）。同一失败被计 2-3 次 | 按 tool_call_id 去重，保留最早 id |
| 2 | **prev 调用近似** | v1 回扫找最近的 assistant 行取 `cands[0]`，但 **13.3% 的 assistant 行发多个 call**（4,850/36,492），`cands[0]` 经常是错的兄弟 → 实测 **5,256 行（12.6%）prev 不匹配** | 用 tool 行的 `tool_call_id` 精确关联（100% 可解析） |
| 3 | **错误文本是 JSON 信封** | `exit_code != 0` 分支返回**整个 JSON** 当错误文本，而真错误在 `output` 字段 → **1,930 条里 1,819（94%）被误判 UNCLASSIFIED** | 抽 `output` 字段分类 |
| 4 | **忽略 exit_code_meaning** | Hermes 把非零退出的**原因**放在 `exit_code_meaning`。**1,334 行**的 `output` 和 `error` 都为空，唯一可读文本在这个字段 → 1,297 条错误文本为空 | 也读 `exit_code_meaning` |
| 5 | **假阳性** | Hermes 显式标注 `exit_code_meaning: "No matches found (not an error)"` / `"Files differ (expected, not an error)"` → **51 行被当成失败** | 带 "not an error" 的判为成功 |
| 6 | **SIGTERM 算成 agent 失败** | exit -15/-9 是 Hermes 自己杀的（外部终止），不是 agent 的路由失误 → 混进分母 | 归为 INTERRUPTED，排除出路由分母 |
| 7 | **background payload 形状不同** | background job 的文本在 `output_preview`（不是 `output`），且 `exit_code` 是**字符串** `"1"` 不是 int → `isinstance(ec, int)` 恒 False → **88 行真失败被静默当成成功** | 读 `output_preview`，exit_code 强制转 int |

**修完后 UNCLASSIFIED 从 79% 降到 78%（仍有 1,295 条真空输出失败），DETERMINISTIC 从 16% 升到 17.6%。**
剩下那 1,295 条 payload 是 `{"error": null, "exit_code": N, "output": ""}` —— **真的哪里都没信息**，
属于诚实的「信息不足」桶，不该硬塞进某个类型。

## ★ 通用教训

### 教训一：「0 发现」和「干净得可疑」永远要先自证「我读到了数据」
首版 UNCLASSIFIED 79%、STOPPED_SILENT 93% —— 这种「大部分归一类」的干净分布，
是**分类器根本没读到失败文本**的最强信号。见到就查。

### 教训二：★ 失败率统计的第一件事是**排除「退出码非零但语义正常」的分支**
`test -f X && cat X` 在 X 不存在时 exit 1。这是正常语义。
不排除它，你的「工具失败率」里塞满了正常情况，
而且**每一次都会被 agent 当成故障 → 静默 → 吞掉告警**。
**审计失败率 ≠ 审计故障率。**

### 教训三：payload 形状比 payload 内容更容易出错
同一个 `terminal` 工具，前台 job 的 payload 是 `{"output","exit_code","error"}`，
后台 job 是 `{"output_preview","exit_code":"1"(str),"status","pid",...}`。
**按字段名写解析器，等于给每种形状留一个静默漏检的洞。**
→ 写审计器前先**枚举本机所有实际出现的 payload 形状**（`GROUP BY key set`）。

### 教训四：`exit_code != 0` ≠ 失败，`exit_code == 0` ≠ 成功
本机有 `exit_code_meaning: "Non-zero exit (often normal -- e.g. 'git diff' returns 1 when files differ)"`。
**退出码只是线索，语义在旁注字段里。**

### 教训五：把「外部终止」和「agent 的选择」分开
SIGTERM/SIGKILL/OOM/timeout 是 Hermes 杀的，agent 没有选择权。
混进路由分母会把「环境杀了我」算成「agent 决策差」。

### 教训六：并行 tool call 会打断「前一次调用」的假设
13.3% 的 assistant 行发多个 call。回扫找 `cands[0]` 在并行场景下**必然错**。
→ 任何「找出这次调用是谁发起的」的需求，都要用 `call_id` 精确关联，不要用位置近似。

## 脚本

```bash
# 审计（默认 ~/.hermes/state.db）
python3 ~/.hermes/skills/research/agent-recovery-routing-2026/scripts/recovery_routing_audit.py

# JSON 输出
python3 .../recovery_routing_audit.py --json

# 落盘（含 events 明细）
python3 .../recovery_routing_audit.py --output /tmp/rr.json

# 负控（45 项断言，必须全 PASS 才算数）
python3 ~/.hermes/skills/research/agent-recovery-routing-2026/scripts/recovery_routing_negative_test.py
```

## 验收标准

**负控脚本 45 项断言全 PASS 才算交付**，包含两层：

- **LAYER 1 —— 构造反例**（证分类逻辑对）：8 种失败类型各一例、5 种动作映射各一例、
  三个 bug 各自的回归断言、terminal vs routing 的区分、`[SILENT]` 分桶、空输入不崩。
- **LAYER 2 —— 真实数据变异 + 已知阳性**（证审计链路通）：
  - **已知阳性必须被检出**（从真实 db 里手挑一条 DETERMINISTIC 失败，断言它出现在输出里）
  - **变异真实数据**：把一条成功行改成失败 → 必须被检出；还原 → 必须消失
  - 通用不变量：无重复证据行 / 路由决策必带 next_tool / 分母三项相加等于总数 / 百分比和为 100 / 去重确实删掉 2551 行 / 两次跑结果一致

> **为什么必须两层**：构造反例只能证明分类逻辑对，**证明不了审计链路是通的**
> （路径没覆盖？SQL 没抽出来？DB 没解析对？）。变异真实数据才能证明链路通。
> 而「已知阳性必须被检出」是唯一能同时证明两者的断言 —— 首版就是靠它发现
> 「command not found」在本机根本不存在（本机用的是 Traceback 形式）。

## 来源

- arXiv:2612.09291 — Trace Triage: Learning to Route Recovery for Failed Agent Executions（2026-12-06）
  - https://arxiv.org/abs/2612.09291
  - 代码/数据集：https://github.com/FahimIslam731/TraceTriage
