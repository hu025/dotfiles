---
name: agent-constraint-survival-2026
description: 用户约束在上下文压缩后是否还活着——Governance Decay/ConstraintRot 2026 证据 + Hermes 压缩摘要实测审计器。Use when a long-running session forgets a rule the user set, when auditing what context compaction drops, or when designing constraint pinning / re-injection.
license: MIT
metadata:
  author: saber
  version: "1.0"
  created: "2026-12-26"
---

# Agent 约束存活率 —— 上下文压缩里的 Governance Decay

## When to Use This Skill

- 长会话（或被压缩过的会话）出现「用户早就说过不许这样」的返工
- 要判断「压缩到底丢了什么」——尤其过程约束、禁令、禁止触碰的文件
- 设计约束的**钉住/重注入**机制（constraint pinning）
- 需要在本机量一个可复现的存活率数字，而不是引一篇论文

## When NOT to Use This Skill

- 讨论「该不该压缩、什么时候压」→ `agent-context-compression-policy`
- 讨论「压缩后上下文长度/成本」→ `agent-context-compression-policy` / `agent-finops`
- 讨论技能召回/记忆召回 → `agent-capability-exposure-2026` / `skill-uplift-attribution`
- 本技能只回答一件事：**用户说过的约束，在压缩摘要里还在不在**

---

## 核心论点

**压缩对「做什么」很宽容，对「怎么做事 / 不许碰什么」近乎无差别抹除。**

| 文献 | 关键数字 |
|---|---|
| Governance Decay / ConstraintRot (arXiv:2606.22528) | 政策在上下文里时违规率 0% → 压缩后 30%（最差模型 59%）；约束被摘要丢掉时违规 38%，存活时 0%。Constraint Pinning 修回 0%，成本 ≈47 pinned token（<0.5%） |
| Benchmarks Are Surprisingly Compaction-Friendly (arXiv:2610.31778) | 真实 SWE 会话：压缩丢「how to work」**35.9%**、「don't touch X」**36.8%**，而「what to build」仅 6.2% —— 过程约束比功能需求脆弱约 6 倍，且随压缩次数单调恶化 |
| What Compression Preserves (NeurIPS 2026) | 只出现在一条早期可压缩消息里的需求 82%/87% → **22%/32%**；被工具流量反复 cue 的需求稳在 89–100% |
| State Integrity Collapse (arXiv:2610.31314) | **88.6% 的失败是行为漂移**（能复述但不执行），不是遗忘 —— 所以「再提醒一次」不会修好，只有重注入+每轮校验才有效 |
| AI Guardrail Survival (arXiv:2608.11392) | 必须有**在有损上下文之外**的约束注册表，每轮对着摘要校验；只检测不重注入等于没做 |

可迁移结论三条：
1. **别把约束写在散文里**，写进会被每轮重新注入的文件（MEMORY.md / USER.md / SOUL.md / skills）——这是唯一"存活率 100%"的路。
2. **摘要里的「## Constraints & Preferences」段落是重点怀疑对象**：有段落 ≠ 有内容。
3. 检测（发现丢了）不够，必须**重注入**。

---

## 本机 Hermes 实测（hermes-agent v1.1.0）

审计器：`scripts/constraint_survival_audit.py`（确定性 token 重叠，无 LLM 判分）
辅助：`scripts/verify_cron_branch.py`（验证摘要模板分支缺陷）

### 三个实锤缺口

| # | 缺口 | 证据 |
|---|---|---|
| 1 | **cron 分支是弱化版模板** | `agent/context_compressor.py` 的 `## Constraints & Preferences`：`has_user_turn=True` 明确要求安全约束「MUST be quoted VERBATIM」；`has_user_turn=False` 只有一句 "[Runtime, configuration, and technical constraints only. Do not invent user preferences.]" → VERBATIM=False / safety=False。**无真实用户轮次的会话（含本机 cron job）走的是弱化分支** |
| 2 | **确定性兜底路径写出零约束的约束段落** | `_fallback_summary_for_window` → `_build_static_fallback_summary`：段落里只有 3 行样板（"This fallback was generated locally without an LLM summary call." 等），**零条用户约束**。本机 6 份真实摘要里 1 份是兜底产物 |
| 3 | **Hermes 自己往 user 角色注入伪约束** | `gateway/run_busy.py` 的 "Do not guess a reply destination when these fields are insufficient."、`gateway/run_notifications.py` 的 "Do not treat it as user input..." 都以 user 角色进消息流。**朴素审计器会把它们当用户约束**（第一版此处误报率最高） |

### 本机数字（确定性口径）

```
压缩摘要样本            : 6 份（5 LLM + 1 确定性兜底），6 个会话
会话级用户约束          : 3 条（另 1 条被识别为 Hermes 自身通知，已排除）
存活于摘要任意位置      : 1/3 (33.3%)
存活于 ## Constraints & Preferences : 0/3 (0.0%)
逐字存活 (>=0.80)       : 0/3 (0.0%)
丢失                    : 2/3 (66.7%)
```

掉落的都是**会话级常驻规则**，不是临时任务：
- 「cloudflare warp关掉，我需要的时候找你开」
- 「这三个能安装的安装，不能安装的选对自己有益处的能力实现」

唯一存活的那条**同时存在于会被重新注入的 skills 文件里** —— 靠外部复制，不是摘要器忠实。
同一天复跑（候选提取收紧后）样本变为 2 条约束 / 0 存活 —— **样本量个位数，不构成统计结论**，方向与文献一致而已。

### 方法学陷阱（写审计器必踩）

1. **假阴性源头**：Hermes 注入的 bookkeeping 文本 + 工具输出回显会被当成用户约束 → 必须按源码派生的 INJECTED_BLOCKLIST 剥离，否则丢失率虚高（曾报 29.5%）。
2. **假阳性源头**：粘进 user 轮的整本小说正文 / shell 日志会被提取成"禁令" → 要过滤长文本和日志形状。
3. **CJK 必须 bigram**：中文约束用单字切分会全被 token 长度过滤掉（等于对中文空操作）。
4. **要用来源归因**：约束同时存在于会被重新注入的文件时，应归因到「durable」，不能算摘要器的功劳。

### 验收

`python3 constraint_survival_audit.py --selftest` → **13/13 PASS**（含正例 ≥0.6、反例 <0.6、注入文本剥离、网关信封剥离、中文 bigram、空输入得 0.0 而不是 1.0、"用户自己讨论失败"要保留）。`--json` 输出机器可读报告，退出码 0。

---

## 用法

```bash
python3 scripts/constraint_survival_audit.py                  # 人读报告
python3 scripts/constraint_survival_audit.py --json out.json  # 机器可读
python3 scripts/constraint_survival_audit.py --selftest       # 正反例自检
python3 scripts/constraint_survival_audit.py --db /path/state.db
python3 scripts/verify_cron_branch.py                         # 复验模板分支差异
```

---

## 来源

- https://arxiv.org/abs/2606.22528 — Governance Decay / ConstraintRot
- https://arxiv.org/pdf/2610.31778 — Benchmarks Are Surprisingly Compaction-Friendly
- https://neurips.cc/virtual/2026/loc/paris/176245 — What Compression Preserves
- https://arxiv.org/pdf/2610.31314 — State Integrity Collapse
- https://arxiv.org/pdf/2608.11392 — AI Guardrail Survival
- 本机源码：`~/.hermes/hermes-agent/agent/context_compressor.py`、`gateway/run_busy.py:875`、`gateway/run_notifications.py:101`
