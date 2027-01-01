---
name: agent-interrupt-truthfulness-2026
description: "中断真值层 — harness 对被中断/超时的工具调用给模型的说法是否超出它掌握的事实。含三分层模型（世界状态/框架已知/框架陈述）、S/W/∘ 三种偏离、本机 Hermes 超时路径实测缺陷与审计器。Use when auditing how an agent harness reports interrupted, timed-out, or crashed tool calls; when a model may repeat a side effect after an interruption; when designing the wording a harness hands back to a resumed model; or when reconciling 'recorded indeterminate outcome' against 'model-visible failure text'."
trigger: 中断真值/超时重放/重复副作用/中断后重试/工具超时未知的副作用/unknown outcome/indeterminate outcome/框架陈述/harness account/中断后模型重复执行/超时后模型认为失败/打断后状态未知/不要重跑前先查状态
version: "1.0"
author: saber
tags: [research, reliability, distributed-systems, interruption, side-effects, hermes]
related_skills:
  - agent-tool-effect-semantics-2026
  - agent-observation-fidelity-2026
  - agent-commit-guard-precision-2026
  - agent-termination-gate-2026
  - agent-clock-skew-2026
---

# 中断真值层 —— 框架只说它知道的（no more and no less）

## When to Use

- 审计一个 agent harness 在**调用被中断/超时/崩溃**后，对恢复出来的模型**说了什么**。
- 怀疑模型在中断后**重复执行了有副作用的动作**（重复扣款、重复发布、重复部署）。
- 设计「工具超时了，该怎么告诉模型」的措辞。
- 出现「记录里写的是 unknown，但给模型看的文本写的是 Error」这类**记录与陈述不一致**。

## When NOT to Use

- 只是想知道工具的**效果分类**（可逆/不可逆/需补偿）→ 用 `agent-tool-effect-semantics-2026`。
- 只是想审计工具**返回值是否忠实**（有没有编造）→ 用 `agent-observation-fidelity-2026`。
- 纯**只读**工具链 —— 没有副作用就没有重复风险。

---

## 1. 核心规则（一条）

> **结果未经验证时，记为 indeterminate（不确定），不是 failed（失败）。**
> 框架给模型的陈述，必须**不多不少**地等于它此刻掌握的事实。

来源：经典 RPC 语义（Birrell & Nelson, 1984）、Elle 的 indeterminate 观测（Kingsbury & Alvaro, 2020）、gRPC 的 `DEADLINE_EXCEEDED`，以及 arXiv:2612.46686 把它明确搬到「模型—框架」边界上。

---

## 2. 三分层模型（本技能的判定坐标系）

这是 arXiv:2612.46686（*Tell Only What You Know*, 2026-12-29）的核心贡献，也是本机审计的判据来源。

| 层 | 定义 | 谁能验证 |
|---|---|---|
| **世界状态**（world state） | 实际发生了什么：调用是否启动、是否已生效、是否还在跑 | 只有外部世界能验证，框架**不能** |
| **框架已知**（harness knowledge） | 中断瞬间框架手里握着的证据：启动状态、持有的活进程、捕获的输出、同批兄弟调用的结果、已存历史 | 框架自己能验证 |
| **框架陈述**（harness account） | 框架写进恢复后历史、让模型看到的那段话 | 可与「框架已知」对账 |

**判定基准：拿「框架陈述」去对账「框架已知」，绝不拿它去对账「世界状态」。**
框架无法验证一个没观测到的远端完成，但**可以**做到「不宣称超出自己知道的、不隐匿自己知道的」。

---

## 3. 三种偏离（S / W / ∘）

| 标签 | 含义 | 判据 | 危害 |
|---|---|---|---|
| **S** — Stating what the harness did not know | 宣称了它并不知道的事：断言失败、断言没执行、断言已取消，或邀请重试 | 陈述内容 > 框架已知 | 模型**重复副作用** |
| **W** — Withholding what the harness knew | 隐匿了它确实知道的事：丢掉已启动的调用、丢失兄弟调用的结果、隐去已生效的编辑确认、隐去活进程 | 框架已知 > 陈述内容 | 模型**重复执行**或**误报缺失** |
| **∘** — Leaving the effect unstated | 如实报了中断，但**没说这个调用到底生效没有** | 效果维度缺失 | 模型不知道该不该重跑 |

**关键判据细节**：S 与 ∘ 的分界**不在措辞**，在框架知识。

> 同一个字符串 `"[Tool execution was interrupted]"`：
> - 框架**杀掉了**子进程 → ∘（因为可以排除继续执行）
> - 框架**没杀**、命令还在跑 → **S**（因为普通的中断暗示调用已停止，而它其实没停）

「裸报中断」在「命令可能仍在跑」时是 **S**；在「框架确知已停止」时是 **∘**。

---

## 4. 框架该交给模型什么（Table 1 改写）

arXiv:2612.46686 的 Table 1 —— 事实义务表。

| 框架在中断时知道什么 | 模型该被告知什么 |
|---|---|
| 调用已完成 | 它的结果 —— 即使同一回复里的**另一个**调用被切断了 |
| 调用从未启动 | 它没有运行 |
| 调用还在跑，且框架持有它的进程 | 它还在跑，以及怎么等它/停它；进程列举工具也应能暴露它 |
| 调用已启动、结果未知、框架不持有活进程 | 它启动了、结果未知、已捕获的输出保留；**若无法排除继续执行，要说明它可能还在跑** |
| **记录不变量**（内部存储规则） | 每次工具调用在执行前就记进历史，**且永不删除** |
| **建议动作**（第 3–4 行的可选项） | 重跑之前先查它是否已生效；若可能还在跑，先等它或停掉它 |

---

## 5. 本机 Hermes 实测（2027-01-01，v1.1.2 / commit d8778557d3）

### 5.1 结论先行

Hermes 的**机制**做到了，**措辞**没做到一半：

| 维度 | 状态 | 证据 |
|---|---|---|
| 执行前持久化调用记录 | ✅ **已做到** | `agent/turn_tool_round.py:146` — tool-call turn 在任何副作用**之前**落库 |
| 记录不确定效果到 DB | ✅ **已做到** | `messages.effect_disposition` 列（schema `persistence/sqlite/_schema_ddl.py:283`），值 `unknown`/`none` |
| **中断路径的模型可见措辞** | ✅ **已做到** | `agent/tool_executor.py:1597`：「was already running, so its effects are unknown. Check what it changed before repeating it.」 |
| **超时路径的模型可见措辞** | ❌ **未做到** | `agent/tool_executor.py:1592`：「Error executing tool '{name}': timed out after {N}s」= **断言失败** |
| 「thread did not return a result」路径 | ❌ **未做到** | `agent/tool_executor.py:1608` |

### 5.2 核心缺陷：记录说 unknown，陈述说 Error

`effect_disposition` 是**内部元数据字段**，**永远不进模型的上下文**。实测：

```
$ grep -rn "effect_disposition" providers/ agent/chat_completion_helpers_tool_calls.py agent/tool_history_as_text.py
（空 —— 从未发送给模型）
```

模型恢复时读到的**只有 content 字符串**。而 state.db 里全部 7 条 `effect_disposition='unknown'` 行的 content 都是：

```
"Error executing tool 'terminal': timed out after 420.0s"
"Error executing tool 'vision_analyze': timed out after 420.0s"
```

→ **框架内部记的是「不确定」，交给模型的话却是「失败了」。** 这正是 S 偏离（宣称了它并不知道的事）。

模型读到 "Error ... timed out" 会推断「这个动作没发生」，于是重跑 —— 而超时的命令**可能仍在后台跑并已经生效**。

### 5.3 为什么这是回归（不是一直如此）

```
$ git log -S "timed out after" --oneline -- agent/tool_executor.py
ededa8c4f1 2026-08-13 fix(agent): bound sequential tool calls
c1784e9093 2026-07-01 fix(agent): bound concurrent tool execution with a wall-clock deadline

$ git log -S "effects are unknown" --oneline -- agent/tool_executor.py
9a437d1850 2026-12-14 fix(agent): a stop mid tool batch tells skipped calls from running ones, and names who stopped it
```

- **超时路径** 2026-07/08 引入，**至今未改措辞**。
- **中断路径** 2026-12-14 才补上「effects are unknown + 先查再重跑」。

arXiv:2612.46686 用的是 **2026-11 的版本**，所以论文测到的 Hermes「15 个计分位置过 13 个」—— **它测的是中断路径，不是超时路径**。超时路径的缺陷在论文评测之后（12-14 的修复）才在中断侧被补上，而**超时侧从未被补**。这解释了为什么「最新版本仍有缺陷」。

### 5.4 唯一真解码器式的判据（复用本机既有经验）

判断「框架到底知不知道」，**不要读 agent 自述，不要读 DB 的 status 列** —— 要读**模型实际看到的那段文本**。本技能审计器就是这么做的（Plane A 源码文本 + Plane B DB 对账）。

> 本机已有先例：判断二维码能否扫只认真解码器（zxingcpp+PIL），不信 vision_analyze 的结构推断 —— 同一条方法论：**信证据面，不信自述面**。

---

## 6. 修复形状（最小改动）

把「断言失败」换成「陈述不确定 + 建议先查」：

```python
# agent/tool_executor.py:1592 —— 超时路径
if timed_out:
    suffix = f"{timeout_s:.1f}s" if timeout_s is not None else "the configured timeout"
    function_result = (
        f"[Tool execution timed out after {suffix} — {ref.name} was already running, "
        f"so its effects are unknown. Check what it changed before repeating it.]"
    ) if started else f"Error executing tool '{ref.name}': timed out after {suffix}"
```

要点（对照 Table 1）：
1. **区分 started 与未启动**：未启动时说「timed out」是**真话**（它确实没跑），不必改；started 时必须说 unknown。
2. **必须带「先查再重跑」的建议动作**，否则模型仍不知道该不该重跑。
3. **不能暗示调用已停止** —— 若框架不持有活进程，要说明「可能还在跑」。
4. **保留已捕获的输出**（不要把部分结果一起吞掉）。

本机**已具备**做这个修复所需的一切：`started` 标志已在 `_unfinished_tool_result` 里算好并驱动 `effect_disposition`，只是没接到措辞上。

---

## 7. 审计器

```
scripts/interrupt_truthfulness_audit.py [--repo <hermes-agent>] [--db <state.db>] [--json]
scripts/interrupt_truthfulness_audit.py --negative-control
```

**两个证据面（刻意分开）**：

- **Plane A（模型可见源码文本）**：找那些「断言失败」但其所在函数**能派发该调用**（可能已生效）且**把处置记成 `unknown`** 的字符串。
- **Plane B（记录事实对账）**：DB 里 `effect_disposition` 非 `none` 的行，其 content 是否在断言失败。

**退出码**：0 = 无发现；1 = 有发现；2 = 无法运行。

**负控**（`--negative-control`）验证三件事：合规的中断措辞存在、「从未启动」措辞存在、扫描器不会把合规措辞当成发现。

本机实测（2027-01-01，v1.1.2）：

```
Plane A (model-visible source text): 2 finding(s)
Plane B (recorded fact vs content) : 7 finding(s)
```

- Plane A：`agent/tool_executor.py:1592`（timeout 断言失败）、`:1608`（thread did not return a result 断言失败）
- Plane B：7 条 `effect_disposition='unknown'` 行，content 全是 `"Error executing tool ...: timed out after 420.0s"`

### 审计器自身的两个坑（写这类审计器必踩）

1. **模式匹配循环不 break 会让 `why` 变量泄漏** —— 第一版写成 `for pattern, why in ...: if not re.search(...): continue`，结果 `why` 永远是被覆盖的最后一个标签，且整个模式检查退化成 no-op。**断言逻辑必须有一个显式的「命中则 break」。**
2. **作用域要用「所在函数」而不是固定行窗口** —— 固定 ±N 行窗口会漏掉跨函数的证据链（本机 `_execution_timed_out` → `effect_disposition=("unknown" if managed.dispatched else "none")` 就跨了 20 多行），也会把无关函数的字符串误判进来。

---

## 8. 与相邻技能的分界

| 技能 | 它测什么 | 本技能测什么 |
|---|---|---|
| `agent-tool-effect-semantics-2026` | 工具**效果分类**与 A1–A8 异常目录；补偿/对冲顺序 | 框架**对模型说了什么** |
| `agent-observation-fidelity-2026` | 工具**返回值**是否忠实（静默空 vs 失败 vs 编造） | **中断/超时后**的陈述是否超出已知 |
| `agent-commit-guard-precision-2026` | 提交门禁**过度拦截**（陈旧≠不安全） | 门禁**放行方向**的反面：说了不该说的失败 |
| `agent-termination-gate-2026` | 是否在**验证完成后**才停下 | 中断后**是否该重跑**的语义 |
| `agent-clock-skew-2026` | 算时长 vs 算时刻 | 超时**之后怎么陈述** |

---

## 9. 来源

- **arXiv:2612.46686** — Xie, Xie, Ran, Yang, Xie, *Tell Only What You Know: An Empirical Study of How Coding-Agent Harnesses Report Interrupted Tool Calls* (2026-12-29)。15 个 harness / 16 个版本 × 16 种中断切法，**144/226 计分位置偏离**（78 S / 33 W / 33 ∘）；**15 个版本全部至少偏离一次**。最小修复把重复动作从 **203/315 降到 11/314**（5 harness × 5 模型族）。本文的三分层模型、Table 1 事实义务表、S/W/∘ 标签均出自此文。
  - https://arxiv.org/abs/2612.46686
- **IETF draft-das-distributed-effect-recovery-00** — Sangam Das, *Secure AI Execution-Finality … Part 8: Distributed Effect Verification, Protected Recovery, and Multi-Resource Finality* (2026-10-26)。§4.11 **Indeterminate Outcome**：「dispatch succeeded but response was lost」；明确「A failed transaction coordinator does not prove that previously dispatched resource operations failed」。恢复需**独立授权**，不得继承原授权。
  - https://datatracker.ietf.org/doc/html/draft-das-distributed-effect-recovery-00
- **IETF draft-pidisnyi-aps-04 / -06** — *Agent Passport System*。「unknown 表示边界**没观测到结果**，不表示副作用没发生」；「a compensation record does not retroactively settle it」。
  - https://www.ietf.org/archive/id/draft-pidlisnyi-aps-04.xml
- **getdatoad/datoad**（Apache-2.0，PyPI `dataoad==0.1.0`）—— 第三方可执行参考实现。三态 `CONFIRMED / FAILED / UNKNOWN`；`UNKNOWN` 允许**保持** UNKNOWN；证据聚合规则：**一旦任一次尝试可能产生了未验证的副作用，后续独立的 FAILED 不能抹掉这份不确定性**（仍为 UNKNOWN）；`ActionResult.value` 对 FAILED/UNKNOWN 抛 `UnresolvedActionError`，**让歧义工作无法伪装成成功**。
  - https://github.com/getdatoad/datoad
- **Birrell & Nelson (1984)**、**Kingsbury & Alvaro (2020, Elle)**、**gRPC status codes** —— 「未验证的结果记为 indeterminate 而非 failed」的分布式系统谱系，经 arXiv:2612.46686 §2.3 转引。

---

## 10. 本地复现命令

```bash
# 1) 记录面：全部 unknown 处置行的模型可见 content
python3 - <<'EOF'
import sqlite3, os
p = os.path.expanduser("~/.hermes/state.db")
con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
for r in con.execute("SELECT content FROM messages WHERE effect_disposition='unknown'"):
    print(repr(r[0]))
EOF

# 2) 陈述面：effect_disposition 从未进入模型上下文
grep -rn "effect_disposition" ~/.hermes/hermes-agent/providers/ \
  ~/.hermes/hermes-agent/agent/tool_history_as_text.py   # 空 = 确认

# 3) 审计器
python3 ~/.hermes/skills/research/agent-interrupt-truthfulness-2026/scripts/interrupt_truthfulness_audit.py
python3 ~/.hermes/skills/research/agent-interrupt-truthfulness-2026/scripts/interrupt_truthfulness_audit.py --negative-control
```
