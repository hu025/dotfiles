---
name: agent-config-provenance-2026
description: "Agent 配置溯源 — 这次行为到底是哪一版 SOUL/记忆/技能/配置产生的，配置变更能否归因到具体 session"
version: 1.0.0
author: Luna
license: MIT
metadata:
  hermes:
    tags: [agent, provenance, config, audit, lineage]
    related_skills: [hermes-ops-playbook, agent-config-provenance, agent-capability-exposure-2026]
---

# Agent 配置溯源（2026）

## When to Use

- 改了 SOUL.md / MEMORY.md / 某个 SKILL.md 之后，想知道「哪些 session 受影响」
- 要把一次行为变化归因到具体某次配置编辑
- 要审查「agent 实际跑的配置是不是可回滚/可 diff 的」

## When NOT to Use

- 只想读当前配置值 → 直接 `hermes config get <key>`
- 想知道当前 Hermes 版本 → `git describe --tags`（见 `hermes-ops-playbook`）
- 配置键是不是「活的」 → 见 `hermes-ops-playbook` 的「死键判定」一节

---

## 一、核心问题

一个 agent session 跑的时候，「生效配置」是**渲染出来的**，不是某个版本指针：

```
SOUL.md + memories/MEMORY.md + memories/USER.md + config.yaml + 技能索引
   → 渲染成 system_prompt → 存进 sessions.system_prompt
```

所以 `system_prompt_hash` **不等于**「配置版本号」。它是个**派生值**：
每次 MEMORY / USER / 人格 / 技能索引变了就变，哪怕没人改过配置源码。

**结论：prompt hash 只能用来「重建当时跑了什么」，不能用来回答「当时发的是哪一版」。**

---

## 二、本机实测结论（2026-12-24，Hermes v1.1.0）

审计脚本：`scripts/config_provenance_audit.py`（只读，退出码恒 0，是审计工具不是门禁）

| 检查 | 判定 | 实测 |
|---|---|---|
| C1 生效配置有内容指纹 | ENFORCED | 4 个组件（SOUL/MEMORY/USER/config.yaml）算 sha256，合并指纹 `4e2575ecfa72` |
| C2 引导性配置纳入版本控制 | **GAP** | tracked=[]，untracked=[SOUL.md, MEMORY.md, USER.md, config.yaml, cron/jobs.json] |
| C3 session → 配置版本血缘 | ENFORCED（有保留） | 8920 session，8918 有 system_prompt_hash，但**2166 个不同 hash**；`config_version` 列不存在 |
| C4 技能正文变更可归因 | **GAP** | 2565 个技能文件；system_prompt 只嵌 name+description，**正文改动不改 prompt hash** |
| C5 重复传播 | INFO | `.hermes/skills` 内 10.63% 文件在重复组，dotfiles 侧 11.2%；总冗余 51.27% —— 但大部分是**有意的 dotfiles→runtime 镜像**，真正的信号是**同一 root 内**的重复 |
| C6 prompt-hash 抖动 | **GAP** | 2205 个存储 prompt → 2205 个不同 hash；mean jaccard 0.9369 / median 0.9993；**190 个 session 的 jaccard < 0.60**（高漂移桶） |

### ★ C6 是最反直觉的一条

`drift_buckets`: low(j≥0.95) 1989 / mid(0.80-0.95) 9 / med(0.60-0.80) 16 / **high(j<0.60) 190**

**N 个 session 对应 N 个 hash，中间没有任何配置编辑。**
一个「配置版本」必须是稳定的——这个 hash 不稳定。所以：

- ✅ 用 `system_prompt_hash` → **重建当时跑了什么**（配合 skill 指纹定位是哪份技能）
- ❌ 用 `system_prompt_hash` → **哪一版配置上线了**

要后者，必须自己引入显式版本标记（例如在 config.yaml 里放 `config_version:` 字段，
或给 SOUL/MEMORY 打 git commit 引用）。

### ★ C4 的含义

技能正文是「行为规则」的真正载体，但 system prompt 只嵌 `name+description`。
→ **改技能正文完全不会改变 prompt hash**，用 prompt hash 做归因会漏掉这一整类变更。
脚本因此额外算了 `description_index_fingerprint_12`（`6e3f50791886`）和
`full_body_fingerprint_12`（`ed092b3fa780`）两个指纹——**正文级指纹才是行为归因的粒度**。

---

## 三、落地动作

### 1. 跑审计

```bash
python3 ~/.hermes/skills/research/agent-config-provenance-2026/scripts/config_provenance_audit.py
# --json  机器可读
# --quiet 只出 ENFORCED/GAP 行
```

退出码恒 0 —— 它是审计工具，**读报告**，不要拿它的退出码当门禁。

### 2. C2 的修法：把引导性配置纳入版本控制

本机 `SOUL.md` / `memories/MEMORY.md` / `memories/USER.md` / `config.yaml` /
`cron/jobs.json` **全都不在 git 里**。后果很直接：
**配置无法 diff、无法 review、无法回滚**——改坏了只能靠记忆恢复。

⚠️ 但**不要**直接把 `config.yaml` 塞进 git：它含凭据。
正确做法是只跟踪**脱敏后的**配置（凭据用环境变量占位）。

### 3. C6 的修法：显式版本号

在 `config.yaml` 顶层加一个 `config_version:` 字段（单调递增的短串或
SOUL 的 git commit），写入 session 行。这样「哪一版上线」就有了稳定指针，
不必再拿 prompt hash 当版本号。

### 4. 归因技能行为变更的正确粒度

改技能后，用 **full_body 指纹**而不是 prompt hash 来确认变更生效。
描述索引指纹只在你改了 frontmatter 的 `description` 时才动。

---

## 四、边界与诚实说明

- C5 的 51.27% 冗余**不能**直接读成「配置在乱复制」——脚本已经把
  「dotfiles→runtime 的有意镜像」和「同 root 内真重复」分开报了。
  **引用数字前先看 per_root。**
- 本机 `git_tracked` 全为 false 是因为这些文件根本不在任何 git 仓库里
  （`~/.hermes/` 不是 repo），不是「在 repo 里但没 add」。
- 本技能只覆盖**配置/提示/技能层**的溯源。工具行为的溯源走
  `agent-fault-detection-otel`（span 级），
  失败归因走 `research/agent-failure-attribution-2026`（分层 + ETD）。

---

## 来源

**本机实测**
- 脚本：`scripts/config_provenance_audit.py`（只读，6 项检查 C1..C6）
- 数据源：`~/.hermes/state.db`（sessions 表，8920 sessions）
- 配置组件：`~/.hermes/SOUL.md`、`~/.hermes/memories/MEMORY.md`、
  `~/.hermes/memories/USER.md`、`~/.hermes/config.yaml`
- 技能文件：`~/.hermes/skills` + `~/dotfiles/skills`（2565 文件）

**相关技能**
- `hermes-ops-playbook` — 配置键「活的还是死的」判定、gateway 重载、cron 维护
- `research/agent-capability-exposure-2026` — 技能索引的 token 成本与路由命中率
- `research/agent-fault-detection-otel` — 运行时的 span 级溯源
