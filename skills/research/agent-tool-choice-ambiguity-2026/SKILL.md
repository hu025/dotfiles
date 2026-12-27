---
name: agent-tool-choice-ambiguity-2026
description: 工具选择歧义层（ToolChoiceConfusion）——当多个工具都"看起来对"时，agent 有什么可用于消歧？Use when the model picks the wrong tool among siblings, when tool descriptions overlap, or when auditing search_hint/listing cue coverage.
license: MIT
metadata:
  author: saber
  version: "1.0"
  created: "2026-12-25"
---

# 工具选择歧义 —— 选哪个，而不是能不能选

## When to Use This Skill

- 模型在姊妹工具间反复选错（`qq_send_image` vs `qq_send_voice`；`browser_exec` vs `execute_code`）
- 怀疑工具描述重叠、或 `search_hint` 没被用上
- 要量一量「本机工具目录里有多少对可混淆」

## When NOT to Use This Skill

- 工具**暴露多少**（候选集深度、召回）→ `agent-capability-exposure-2026`
- 工具 **schema 表示**本身造成的偏差 → `tool-schema-bias`
- 工具**参数**校验/修复 → `agent-tool-arg-repair-2026`
- 工具**副作用**的补偿/幂等 → `agent-tool-effect-semantics-2026`
- 本技能只管「多个都语义合理时凭什么分开」这一步

---

## 文献侧（2026 新证据）

- **ToolChoiceConfusion / CMTF**（arXiv:2606.06284）：把工具选择从「相关性」重定义为「**工具暴露**」——
  语义合理但当前步**因果上不必要**的工具会拉低可靠性。2448 次 task-method-model、102 任务 / 100 工具 / 4 后端：
  CMTF 与最强因果基线同为 0.99 成功率，但每步可见工具 100→1，token 降约 90%。
  区分 **causal path**（整条因果路径全暴露，1.90 工具/步，仍有 wrong-tool）与 **causal frontier**（只暴露最小下一步前沿，1.00 工具/步）。
- **Tool Attention**（arXiv:2604.21816）：MCP Tax 10k–60k token/轮；**ρ<0.3（上下文占用>70%）时推理质量断崖**，模型开始幻觉工具参数、**混淆不同工具的参数**。两阶段 lazy schema loading。
- **ToolScope**（ACL-2026）：真实工具集普遍有**同名同描述的重叠工具**；合并 + 按查询过滤提升 **8.38%–38.6%**。
- **JTPRO**（ACL-2026 Findings）：根因两条——通用 one-size-fits-all 提示 + 欠指定的 schema；联合优化优于单独优化任一侧，相对超 GEPA 5%–20%。
- **TATS**（Applied Sciences 2026）：去掉名字与描述后，**参数匹配仍保 62.1%**，描述检索仅 30.2% —— schema 形状比描述更承载选择信号。
- **ContDa**（ACL-2026）：重叠工具的歧义**不能靠逐个精修描述解决**，必须成组调整（cluster + fallback/互补关系笔记）。

---

## 本机实测（hermes-agent v1.1.0）

审计器：`scripts/tool_choice_audit.py`（5 轴，直接读真实 `tools.tool_search_catalog.build_catalog`，非 fixture）

| 轴 | 实测 | 含义 |
|---|---|---|
| catalog | 43 工具 / 21 toolset | — |
| A1 契约覆盖 | 21/43 (48.8%) | **判据偏松**（"returns" 被算成 effect cue）需收紧 |
| A2 hint 覆盖 | `search_hint` **0/43**、listing cue **0/43** | Hermes 唯一已支持的消歧通道**完全未用** |
| A3 消歧缺口 | **0/43** listing 行带分离线索 | 模型读到的清单行从不区分兄弟工具 |
| A4 可混淆对 | **10 对**（Jaccard≥0.45） | 全是 `qq_send_file/forward/image/video/voice` 两两 0.500 |
| A5 真实错选 | 320k+ message 行扫描（可用，但无 ground-truth 标签，只作参照） | — |

### 已实测的叠加 bug（两个一起，等于把 QQ 工具族变成空壳）

- **Bug A — `register(description=...)` 被静默丢弃**：`tools/registry.py::_definition()` 只展开 `entry.schema`，**从不读 `entry.description`**。内置工具把描述写在 schema 内，插件走 `register_tool(description=...)` → 两条路径不兼容。
- **Bug B — 插件 schema 是旧扁平形状**（顶层 `type/properties/required`，无 `parameters` 键）→ `_definition` 产出的 `parameters` 非 dict → sanitizer 换成 `_empty_object()` → **参数定义全部蒸发**。
- 合并后果：本机 **7 个 `qq_*` 工具**（onebot-platform 插件）发出时 **description 空 + parameters 空**；`tool_describe("qq_send_voice")` 返回空描述 + 空 properties。
  同时 `_entry_search_text` 只索引 `'qq send voice'`，描述与参数名都不进检索索引。
  真实 `tool_search` 跑 "send a voice message" → 5 个候选、`hint=None`。

→ 这就是 TATS 说的 **ambiguity × degradation 叠加**：最大歧义面恰好是描述/参数为空的那些工具。

### 尚未做（下一个接手的人先做这几件）

- A1 判据收紧（`returns` 不算 effect cue）
- 审计器**反例验证**（给一个带 hint 的合成目录，应把 A2/A3 翻成非 0）
- 修 onebot 插件 Bug A/B（独立 git repo：`mario841859784/hermes-plugin-onebot`）

---

## 用法

```bash
python3 scripts/tool_choice_audit.py            # 人读报告
python3 scripts/tool_choice_audit.py --json     # 机器可读
python3 scripts/tool_choice_audit.py --threshold 0.35
```
退出码 0（缺口就是产出），只有脚本自身出错才 1。

---

## 来源

- https://arxiv.org/abs/2606.06284 — ToolChoiceConfusion / CMTF
- https://arxiv.org/pdf/2604.21816 — Tool Attention
- https://aclanthology.org/2026.acl-long.1573/ — ToolScope
- https://aclanthology.org/2026.findings-acl.2017/ — JTPRO
- https://doi.org/10.3390/app162311987 — TATS
- https://arxiv.org/abs/2602.20426 — Trace-Free+
- https://aclanthology.org/2026.findings-acl.1082.pdf — ContDa
