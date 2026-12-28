---
name: agent-observation-fidelity-2026
description: 工具观测保真度 — agent 能否区分「无结果」与「工具失败/截断/被裁剪」。含轨迹级审计器 + 静默空/误导性截断分类 + 本机实测。Use when auditing tool-result faithfulness, silent failures, empty-vs-error ambiguity, silent ingestion, or fabrication after tool failure.
tags: [research, agent-reliability, tool-use, observability, audit]
related_skills: [agent-plan-adherence-2026, agent-failure-attribution-2026, agent-retrieval-barrier-2026, agent-context-file-effectiveness-2026]
version: "1.0"
---

# Agent 观测保真度（Observation Fidelity）

## 核心问题

工具调用**成功返回**，但返回的内容**不足以支撑任务结论** —— agent 无法区分：

| 观测 | agent 看到的 | 实际含义 |
|---|---|---|
| 正常 | 有内容 | 真的拿到了 |
| **静默空** | `{"output": "", "exit_code": 0, "error": null}` | 可能「真的没有」，也可能「根本没跑成」 |
| **误导性截断** | 有内容，但少了中间 | 模型无法从 payload 本身看出缺了 |
| **零计数歧义** | `{"total_count": 0}` | 「没匹配上」还是「搜索失败了」 |
| **响亮失败** | 有 error / 非零退出码 | 模型至少知道失败了 |

论文里叫 **silent ingestion**（静默摄取）：agent 第一次接触就把故障数据当有效事实吞下去，
然后在它上面搭一个**自信的假答案**。

## 文献依据（2026-12 核验，全部真实 arXiv）

| 论文 | 关键数字 |
|---|---|
| **arXiv:2612.26750** *Silent Failures in Tool-Using LLM Agents* | 150 题 × 6 条件 × 8 模型 = 7,199 episodes。**失败可见**时 agent 几乎总停下（工具错误后仅 1.2% 继续答、空结果后 1.8%）；**失败不可见**（证据被删但返回正常段落）时 **33.9% 仍然作答**，其中 78% 是错的。**更大的模型没用**（Qwen 3.5 从 2B 到 9B 无单调改进）；**thinking 有效**（C1 静默失败 52.0% → 12.7%）。 |
| **arXiv:2611.28341** *When Tools Fail, Agents Fabricate* (CMU) | 4 agent × 2,100 次故障运行。恢复正确率只有 19–68%，**6–26% 的运行以自信的编造收场**。**载荷内容比故障类型更重要**：误导性 partial 数据 → 编造 35.2%；结构完全相同的 denial → 只有 16.0%。去掉 CoT **编造 +8.3pp**。verification-first Monitor 把恢复率 45.6% → 56.3%，编造 17.3% → 10.8%。 |
| **arXiv:2609.00035** *SilentProbe* | 审计 2,501 个 OpenAPI 文档：**7.5% 声明枚举，15.2% 声明任何机器可检约束，40.1% 只在散文里写约束**。活体端点：机器可检约束 111/111 诚实报错；**纯散文约束 44/61 静默失败**（p=2×10⁻¹³）。12 模型：**检出 12%，修复 0%，向用户断言假否定 41%，编造数字 12%**。修法：**把词汇写进 schema**，失败率 88/88 → 0/89。 |
| **arXiv:2607.28802** *Model or Harness?* (Scale AI) | 41 种失败模式定位到「交互边 × 故障侧」。**「工具包装器吞掉了错误」= TOOL—MODEL，fault: TOOL**；「工具返回了错误但模型无视」= fault: MODEL。**同一个可见失败，修的地方完全不同** —— 这决定了修复该落在 harness 还是模型。 |
| **arXiv:2611.19056** | *observation fidelity* 是 EDA agent 的瓶颈层（L4 situated），**模型规模到不了**；优化观测比换大模型划算。 |

> ★ **最可操作的一条（SilentProbe）**：故障率由**约束的表达形式**决定，不由模型能力决定。
> 把「只写在散文里的约束」搬进 schema，失败从 88/88 降到 0/89 —— **一行 schema 的改动，不是换个更贵的模型**。

## 本机实测（2026-12-28，Hermes v1.1.2 / commit d8778557d3）

审计面：`~/.hermes/state.db` → `messages` 表 role='tool'，**37,560 条工具结果**。

```
--- 分类 ---
   26296  nonempty
    6403  no_output_field
    1421  loud_failure          ← 响亮失败（模型至少知道）
    1192  unparsable            （1170 条是**被压缩裁剪**的 payload，见下）
     806  partial_truncated     ← 误导性截断
     804  SILENT_EMPTY          ← 静默空（不忠实）
     261  zero_count_ambiguous  ← 零计数歧义
     258  signalled_error
      71  signalled_running
      48  signalled_timeout
```

**三个关键比率**

1. **静默空占全部「空载荷」的比例 = 36.1%**
   （804 静默空 vs 1421 响亮失败）—— 每 3 个空结果里就有 1 个**不带任何信号**。
2. **静默空占全部工具结果 = 2.14%**；占「载荷类」（空+响亮+截断）= **26.5%**。
3. **agent 的后续行为（本地复现论文效应）**

   | 行为 | SILENT_EMPTY | LOUD_FAILURE |
   |---|---|---|
   | 直接文字作答 | **31 (3.9%)** | 15 (1.1%) |
   | 再调工具（重试） | 592 (73.6%) | 162 (11.4%) |
   | 简短回复 | 181 (22.5%) | 1244 (87.9%) |

   → 静默空之后 agent **更可能直接给答案**（3.9% vs 1.1%，≈3.5×），
   但**压倒性地会去重试**（73.6%）。本地效应方向与论文一致：
   故障可见时 agent 老实停下（87.9% 走响亮失败路径），故障不可见时它**先重试再答**。

### 根因（不是模型问题，是 harness 问题）

**804 条静默空里 707 条来自 terminal**，96 条来自 execute_code。
把 terminal 那 707 条的原始 shell 命令还原出来，按形状归类：

| 数量 | 命令形状 | 为什么 exit 0 却空 |
|---|---|---|
| 220 | `cmd \| tail/head/cat/wc` | 管道最后一个消费者退出 0；**上游失败被吞** |
| 208 | other | — |
| **192** | **`cmd \|\| true` / `\|\| echo`** | **`\|\|` 的兜底分支退出 0，掩盖上游失败** |
| 74 | `cmd > file` | stdout 重定向到文件，终端无输出可看 |
| 13 | `cmd 2>/dev/null` | stderr 被丢弃 |

**★ 代码级根因（本轮定位到的确切位置）**

`~/.hermes/hermes-agent/tools/terminal_hints.py:163-179` —— `annotate_masked_success()`
本该发出「exit 0 是兜底分支的状态，不是上游的」的告警，但它有一个致命前置守卫：

```python
def annotate_masked_success(command: str, output: str) -> Optional[str]:
    cmd = command or ""
    window = (output or "")[:_SCAN_CHARS]
    if not cmd or not window or _first_token(cmd) in _READONLY_HEADS:
        return None          # ← output 为空时直接返回 None
    if _FAILURE_SHAPES.search(window):   # ← 且要求 output 里有失败特征
        ...
```

**`not window` 这一句让「空输出」永远走不到告警**。
而 `_FAILURE_SHAPES.search(window)` 又要求**输出里有失败文本** ——
但输出被重定向/管道吞掉时，失败文本根本不在 stdout 里，
所以两个条件**同时成立不了**：最需要告警的场景（上游失败 + 输出为空）恰好是唯一不告警的场景。

实测验证：

```
$ python -c "from tools.terminal_hints import annotate_masked_success; ..."
redirect, empty output -> None      ← 静默
pipe tail, empty output -> None     ← 静默
or true, empty output   -> None     ← 静默
```

**这是 harness 侧缺陷（fault: TOOL），不是模型侧缺陷（fault: MODEL）** ——
按 arXiv:2607.28802 的分类，修复该落在 `tools/terminal_hints.py`，不该靠换模型。

### 另一个被顺带挖出来的失真面：被压缩裁剪的 payload

**1,192 条 unparsable 里 1,170 条是「被压缩裁剪」的 payload**，形如：

```
[skill_view] name=agent-engineering/hermes-deep-inspection (12,694 chars) [SKILL_PRUNED: content lost in compression; reload with skill_view(name='...')]
[read_file] read /home/saber/.hermes/self-improvement/research_queue.json from line 1 (8,383 chars)
[web_extract] https://... (18,099 chars)
```

**这比静默空更危险**：它连「这是个剪裁过的摘要」都只在一行字里提一句，
而 `[skill_view]` 那条**根本没有 SKILL.md 正文**，模型只能靠 `reload with skill_view(...)` 提示自己再去拉一次。
另有 **50 条明确标注 `SKILL_PRUNED: content lost in compression`**。

> 对照 212 条 `skill_view` 是完整送达的（带 `skill_dir` 等字段）——
> 也就是说**同一个工具的成功返回有两种形态**，一种完整一种被裁，模型无法从返回结构上预判。

**实测确认这 1,192 条里藏着 0 条静默空**（grep `'"output": ""'` + `'"exit_code": 0'` 命中 0），
所以它们**不污染**上面的静默空统计，但**独立构成一类失真**。

## 工具脚本

### `scripts/obs_fidelity_audit.py` — 轨迹级观测保真度审计器

```bash
python3 ~/.hermes/skills/research/agent-observation-fidelity-2026/scripts/obs_fidelity_audit.py
python3 .../obs_fidelity_audit.py --json        # 机器可读
python3 .../obs_fidelity_audit.py --strict      # 有静默空则 exit 1（可挂 cron 门禁）
```

输出：分类直方图 / 静默空按工具分布 / **agent 后续行为对照**（静默 vs 响亮）/ **根因命令形状** / 三个比率。

### `scripts/test_obs_fidelity_audit.py` — 负控（**42 项断言**）

```bash
python3 ~/.hermes/skills/research/agent-observation-fidelity-2026/scripts/test_obs_fidelity_audit.py
```

覆盖：真阳性/真阴性双向、**空 DB 必须报 0（不得假阳性）**、全响亮 DB 必须报 0 静默空、
单条静默空必须精确报 1、三种 JSON 形状（裸对象 / 尾随上下文 / `<untrusted_tool_result>` 包装）、
中文与特殊字符、命令形状分类。

## 写这类审计器的四个坑（都是负控抓出来的）

1. **state.db 的 tool 结果不是纯 JSON。** Hermes 会在 JSON **后面追加**上下文
   （`{"total_count": 0}  [Subdirectory context discovered: AGENTS.md]`），
   web_search/web_extract 还会套一层 `<untrusted_tool_result source="...">`，
   JSON 嵌套在**一段散文之后**。裸 `json.loads()` 会把 **3,012 条**（8%）误判成 unparsable。
   修法：`json.JSONDecoder().raw_decode()` + 先定位第一个 `{`；
   包装器必须**从标签之后**再找 `{`，否则会抓到散文里的字符。
2. **「agent 接下来做了什么」必须拿全量消息行，不能只拿 tool 行。**
   assistant 行与 tool 行是**交错**的（发起调用的 assistant 行在 tool 行**之前**，
   但下一个 assistant 行在 tool 行**之后**）。只按 tool 行建 session 索引 →
   `behaviour_after` 全量返回 `no_followup`，数字看起来「很干净」但**全是假的**。
3. **bucket 里存什么形状要一开始就定死。** 本轮在 3-tuple / 5-tuple 之间来回改了两次，
   每次都是一个 `ValueError: not enough values to unpack`。
   规则：**bucket 直接存原始 5-tuple 行**，下游按索引取（`r[2]` 取 tool 名），
   不要在中间层重新打包。
4. **`total_count == 0` 不等于静默空。** 搜索类结果**没有 output 字段**，
   它的歧义形态是「零计数」而不是「空输出」；而且 Hermes 已经在 `total_count==0` 时
   附 `complete` 字段（`tools/builtin/files/tool.py:1440`），**这一面已经修好了**。
   把它算进静空会**虚高**。

## 修复建议（本机可落地，按性价比排序）

| 优先级 | 改哪 | 怎么改 | 依据 |
|---|---|---|---|
| **P0** | `tools/terminal_hints.py:167` | 去掉 `not window` 守卫；**新增**「命令形状匹配但输出为空」的告警分支：`\|\| true` / `\| tail` / `> file` 三类各自给一句「exit 0 是 X 的状态」的提示 | SilentProbe：约束形态决定失败率；本机 486/707 条命中这三种形状 |
| **P1** | `tools/results.py` / 工具返回契约 | 让「空载荷」自带一个字段（如 `stdout_empty: true` 或 `note`），**任何**空 output 都带信号 | 本机静默空占空载荷 36.1% —— 一半的空结果没信号 |
| **P2** | skill_view / read_file / web_extract 的裁剪返回 | 裁剪形态要**结构化**（如 `{"pruned": true, "full_chars": N, "reload_with": ...}`），而不是塞在一行前缀里 | 1,170 条裁剪返回，50 条明写 content lost |
| **P3** | 流程 | 审计里**把「静默空」和「零计数歧义」分列**，别合并成一个「不可信」数 | 两者修法不同（P0 vs 已在修） |

> ★ **P0 的一行改法方向**（SilentProbe 的核心可迁移结论）：
> **别指望模型更聪明来发现静默失败 —— 让工具返回本身带上机器可检的信号。**
> 本机 36.1% 的空载荷没有信号，这个数字不靠换模型能降。

## 通用教训

> **「工具调用成功」≠「拿到了可用观测」。**
> 一个返回 `{"output": "", "exit_code": 0, "error": null}` 的工具调用，
> 在 agent 眼里和「确实没有匹配项」**完全一样**。

> **判定「模型该不该发现这个故障」之前，先分清是 harness 的锅还是模型的锅**（arXiv:2607.28802）。
> 同一个可见失败，修 harness 还是修模型是两件事 ——
> 本轮 486/707 条静默空的根因是 `terminal_hints.py` 的一个 `not window` 守卫，
> **换成更贵的模型一行也修不了**。

> **审计器是判定器，判错会给看起来很权威的错误结论。**
> 本轮负控当场抓到自己 3 个真 bug（JSON 形状、session 索引、tuple 形状），
> 其中「全量 no_followup」那个如果没负控就会**输出一个漂亮但完全虚假的「静默空后 100% 无后续行为」**。
> **跑真实数据永远发现不了自己的 bug —— 必须构造反例。**

## 来源

- https://arxiv.org/abs/2612.26750 — Silent Failures in Tool-Using LLM Agents
- https://arxiv.org/abs/2611.28341 — When Tools Fail, Agents Fabricate (CMU)
- https://arxiv.org/abs/2609.00035 — SilentProbe: Measuring Silent Failure in Production APIs
- https://arxiv.org/abs/2607.28802 — Model or Harness? (Scale AI)
- https://arxiv.org/abs/2611.19056 — Observation Fidelity in Execution-Grounded EDA Agents
- https://aclanthology.org/2026.emnlp-demos.64.pdf — AgentCheck (MCP fault-injection workbench)
- https://arxiv.org/abs/2609.26836 — ToolUniverse silent-failure audit
- https://github.com/adnanmalkani/agent-silent-failures — 2612.26750 的代码与标注
- https://github.com/Jasper0122/silentprobe — SilentProbe 的 run 标识与数据
