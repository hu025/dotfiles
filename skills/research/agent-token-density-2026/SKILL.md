---
name: agent-token-density-2026
description: chars/4 脚本盲 token 估计器 vs CJK 感知估计器——对照组、供应商实测密度、以及它污染了哪些决策。Use when token estimates for Chinese/JSON content look far too low, when context-window or stale-timeout decisions misfire, or when auditing which estimator feeds which Hermes decision.
license: MIT
metadata:
  author: saber
  version: "1.0"
  created: "2026-12-26"
---

# Token 密度估计 —— 两个估计器，一个脚本盲

## When to Use This Skill

- 中文/密集 JSON 场景下 estimated tokens 明显偏低、窗口适配判定或超时判定的行为反常
- 要回答「到底是哪个函数在算 token、它影响哪个决定」
- 想复现「同 400 字符，中文与英文拿到不同策略」这个性质

## When NOT to Use This Skill

- 讨论「压什么、何时压」→ `agent-context-compression-policy`
- 讨论「缓存命中/写入账单」→ `agent-prompt-cache-geometry` / `agent-finops`
- 讨论「工具结果该截断多少」→ `agent-truncation-recovery-2026`

---

## 核心：Hermes 同时装了两个估计器

| | 位置 | 算法 |
|---|---|---|
| **A** CJK 感知 | `agent/model_metadata.py::estimate_tokens_rough` | 密 CJK/日文/韩文码点 ~1 token/字，余下按 UTF-8 字节/4 |
| **B** 脚本盲 | `agent/chat_completion_helpers.py::estimate_request_context_tokens` | 一律 `chars // 4` |

**B 的 6 个真实消费点**（`scripts/map_estimators.py` 实扫 call site，非推断）：

- stale-timeout 缩放
- codex stale timeout floor
- **窗口适配检查**（`agent/turn_api_request.py:290`，"这个请求能否装进 window"）
- `request_split` 缓存/非缓存 token 切分（`agent/prompt_cache_lifecycle/in_flight.py`）
- 本地路由上下文记账
- stream monitor 上下文估算

⚠️ **压缩触发器用的是 A 不是 B**（`turn_preflight.py` → `estimate_request_tokens_rough`）。
所以「压缩触发太晚」不归罪于 B。B 影响的是**超时 / 窗口判定 / 缓存切分**。别夸大作用域。

---

## 实测数字

### tiktoken o200k_base 作 ground truth

| 样本 | chars | 真实 | A/真实 | B/真实 |
|---|---:|---:|---:|---:|
| cn_prose | 99 | 87 | 1.14 | **0.36**（-64.4%） |
| cn_tool_output | 117 | 67 | 0.91 | **0.54** |
| mixed_cn_en | 135 | 54 | 1.17 | 0.74 |
| en_prose | 221 | 47 | 1.19 | 1.32 |
| dense_json | 1932 | 936 | 0.52 | **0.52**（-47.8%） |
| code | 243 | 56 | 1.09 | 1.20 |

### 真实供应商 ground truth（直连 api.minimax.chat/v1，MiniMax-M3.1-Flash，扣 216 token 基线）

| 样本 | 净 token/字符 | A/净 | B/净 |
|---|---:|---:|---:|
| 中文 | **0.620** | 1.61 | **0.43** |
| 英文 | 0.211 | 1.18 | 1.19 |
| 密集 JSON | 0.491 | 0.51 | 0.52 |

中文真实密度是英文的 **2.9 倍**，而 `chars/4` 给两者同一个 0.25 —— 方向相反地错。

### 语言相关策略（同样 400 字符）

B 把 中文/英文 估成 **0.566×**，真实是 **2.143×**；A 是 2.13×（对得上）。
→ 同一个「大小」的会话，中文用户与英文用户拿到不同的压缩/超时/窗口判定策略。这是 **D3 轴**的核心结论。

### 安全侧（D4）

`B` 在 6 个样本里 **4 个 undercount**（cn_prose / cn_tool_output / mixed_cn_en / dense_json），
只有 en_prose 与 code 是 overcount。摘要器给的是 `UNSAFE (script-blind estimator undercounts trigger inputs)`。

---

## 用法

```bash
# 审计（需要 tiktoken：装在 ~/.hermes/hermes-agent/.venv，0.14.0）
~/.hermes/hermes-agent/.venv/bin/python scripts/token_density_audit.py
~/.hermes/hermes-agent/.venv/bin/python scripts/token_density_audit.py --json

python3 scripts/map_estimators.py          # 哪些决策消费 B
python3 scripts/provider_truth.py          # 打真供应商取 ground truth（读 ~/.hermes/.env，不回显 key）
python3 scripts/provider_baseline.py       # 先测单请求固定开销（扣基线用）
```

**没有 tiktoken 怎么办**：`token_density_audit.py` 会打出 `UNAVAILABLE ground truth` 并只给 A/B 相对比值 ——
判据从「真实误差」降级为「两估计器分歧」，**不要**把分歧当误差报告。

---

## 来源

- https://github.com/NousResearch/hermes-agent/issues/170566 — 上游同族问题（维护者的 tiktoken 标定：640 行 JSON fixture 估 12,800 vs 真实 24,960；提出 `estimate_tokens_dense` 草案）
- https://github.com/deepseek-ai/deepseek-harness/discussions/10153 — chars/4 脚本盲，22.7% 会话级缺口
- https://github.com/deepseek-ai/deepseek-harness/discussions/10665 — CJK 低估 ~4x 导致压缩后仍超窗
- https://github.com/openclaw/openclaw/pull/70112 — CJK 感知修正的工程实现
- https://praison.ai/docs/features/context-token-estimation — 非 ASCII ~1.3 token/字符标定
