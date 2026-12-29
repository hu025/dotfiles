---
name: agent-termination-gate-2026
description: 终止门禁层 — agent 是否在声明的目标真正被验证完成后才停下(提前停止/假完成/预算截断/无单位模型)。含 2026 五篇论文 + 轨迹级审计器(证据=state.db 写调用与验证器 PASS 结果，不信 agent 自述) + 30 项负控 + 本机 250 轮实测。Use when a cron/agent run stops early, claims completion without verification, when you need to know which runs are even auditable, or when designing a stop condition that an external verifier — not the model — grants.
trigger: 提前终止 / 假完成 / false finish / premature stop / 目标坚持 QGP / PushBench / termination gate / 终止门禁 / 是否真的做完 / 声明完成 / 预算截断
version: "1.0"
author: saber
tags: [agent, reliability, termination, evaluation, observability, cron, audit]
related_skills: [agent-plan-adherence-2026, agent-observation-fidelity-2026, agent-failure-attribution-2026, long-horizon-terminal-bench, agent-tool-effect-semantics-2026]
---

# Agent 终止门禁层 (Termination Gate)

## When to Use

- 想知道某个 cron/agent 轮次**是不是真的做完了**（而不是只看它说做完了）
- 长任务反复「看起来忙了半天但东西没交齐」→ 区分是**提前停止**还是**能力不足**
- 设计停止条件：什么时候允许 agent 说 `done`
- 想先知道**哪些轮次具有可审计性**（多数轮次可能根本没有可计数的目标）

## When NOT to Use

- 只关心最终成功率的趋势 → 用 pass/fail 指标，不要过程审计
- 只有 1-2 个交付物的单步任务 → 统计意义不足

---

## 一、核心结论（2026 文献）

### 1. 提前停止是独立失败模式，不是「任务难」

| 论文 | 关键数字 |
|---|---|
| **arXiv:2605.23574** *Push Your Agent*（QGP / PushBench） | 把 **Quantitative Goal Persistence** 定义成任务本身：agent 必须一直干到**外部验证器**确认 ≥N 个**互不重复**的有效工作单元。指标 = false completion / premature stopping / duplicate submission / **reported-count error**。**标准控制器和 completion-gated 控制器在 DataOps-lite 上完成 0 个实例**，而 **backlog-tracking 控制器 25–50%**；RepoScan 上 state-tracking 控制器 **69–78%** 且重复提交归零。黑盒前沿 agent（Claude Code Sonnet 4.6 / Codex CLI gpt-5.4）50 个 artifact 还行，**100 个 artifact 掉到 3/9**。 |
| **arXiv:2606.09863** *From Confident Closing to Silent Failure* | **false success** 占失败的 **45–48%**（tau2-bench 单控域）、3%（双控 telecom）、**75.8%**（AppWorld 自我评估的编码 agent）。**LLM judge 靠不住**：5 个 judge × 5 种 prompt × 完整任务说明，AUROC 都 **≤0.65**；judge 依赖「自信的收尾措辞」这类表面代理。轻量 **TF-IDF 检测器**（任务不相交）AUROC **0.83 / 0.95**，同标记率下多捞 **4–8×** 假成功，延迟低 3300×。 |
| **arXiv:2608.23623** *When May an Agent Stop?*（ECT） | **Evidence-Carrying Termination**：只有带**类型化证书**（每个必需答案槽 → 在 scope 内的 trace 证据 + 确定性 replay 复算一致）才允许返回 complete。48 任务 × 8 种终止故障：ECT **0/288** 不安全完成 vs critic 核心 **252/288**；held-out 22 cluster 上 **0/66** 提前终止 vs **40/66**，而受支持的完成 **97/132 vs 92/132**（非劣）。**生成与「授权停止」必须分离**：agent 提证书，确定性验证器对照可信合同 + 只读证据账本判。 |
| **arXiv:2607.08964** *Long-Horizon-Terminal-Bench* | 定义 **false finish** = 在高 reward 但**未满足隐藏 verifier** 时提前退出，且**还有大量预算剩余**。早期退出拆出两种能力：**是否选择早停** 与 **能否准确判断还剩多少活**。结论：当前 agent 系统性**高估完成度、在最终验证上投入不足**。 |
| **arXiv:2606.29537** *OSWorld 2.0* | 长程电脑任务上 agent **几乎不花预算在自查与修复（<7%）**，会丢掉中途到达的约束、跳过「完成所依赖的验证」。行为目录里 **premature stop / false done** 单列一类。 |

> ★ **最可操作的一条**：停止权**不能发给政策网络**。外部验证器 / 证书 / 只读账本判完才放行 —— 这是 arXiv:2608.23623 的核心，也是本技能审计器的立场。
> ★ **第二可操作的一条**：**别用 LLM judge 判假成功**。轻量词面检测器（TF-IDF）在 AUROC 和召回上都赢，而且便宜 3300× —— 有了专门的大类之后，词面特征就不再是"粗糙"而是"够用且可校准"。

---

## 二、六种终局分类（审计器的口径）

| 分类 | 含义 |
|---|---|
| `SATISFIED` | verified_count ≥ target |
| `FALSE_FINISH` | 不够数，但 agent **声称**全部完成且无任何披露 |
| `SHORTFALL_HONEST` | 不够数，agent 说了（含"只完成了 3 章"这类**报了具体小数字**） |
| `SHORTFALL_SILENT` | 不够数，既没声称完成也没披露 |
| `BUDGET_STOP` | harness 截断了（超时/迭代上限/无输出/**哨兵文本**） |
| `NO_TARGET` | prompt 里没有可计数目标 |
| `NO_UNIT_MODEL` | 有目标，但单位（条/次/份）**本审计器没有「写→验」路径模型**，计数无意义 |

**证据口径（绝不采信自述）**：
- 目标 ← cron job 自己的 prompt（`jobs.json`）
- 工作单元 ← `state.db` → `messages.tool_calls` 里的 `write_file/patch` **路径**（`第N章`）
- **verified 只在验证器 tool 结果里出现显式 PASS 标记时才算**（调用过不算、返回 FAIL 不算、没结果行不算、验一个本轮没写过的单元不算）
- 终局分类 ← 最后一条 assistant 文本 + `sessions.end_reason`

## 三、本机实测（2026-12-29，最近 250 轮 session）

```
summary: {'NO_TARGET': 168, 'NO_UNIT_MODEL': 42, 'BUDGET_STOP': 28,
          'SHORTFALL_HONEST': 11, 'SATISFIED': 1}
sessions with a countable target: 82 / 250
真正可审计（有目标 + 有单位模型）: 12 / 250  ← 4.8%
FALSE_FINISH: 0
```

**三个结论**

1. **没有假完成**。修好目标抽取后 250 轮里 0 例 `FALSE_FINISH`；本轮漏交的轮次都**自己说了**（`SHORTFALL_HONEST`）。这和 arXiv:2606.09863 的 45–76% 并不矛盾 —— 那边是**判分器依赖自我宣告**的基准，本机是**每轮都要交可核验产物**的 cron。
2. **真正的瓶颈是可审计性，不是遵守度**。**168/250 (67%) 的轮次没有可计数目标**（"全网自主研究""每日进化周报"这类开放式任务），**42 轮**的目标单位是条/次/份而无写→验路径。合起来 **95% 的轮次连「有没有提前停」这个问题都问不出来** → 要上终止门禁，**先得让任务可计数**（这正好呼应 arXiv:2605.23574：QGP 把停止条件变成任务契约的一部分）。
3. **失败集中在两个 job**：`规则怪谈·每日8章` 9 轮差货 + 2 轮截断，`规则怪谈·每日上传` 2 轮差货 + 1 轮截断；`BUDGET_STOP` 28 轮里 25 轮是 UAV 早报（18）和 Daily Evolution Report（7）的哨兵文本。

**已知边界（诚实声明）**

- 审计器只认 `write_file/patch` 路径里的 `第N章`。**通过浏览器/脚本上传的 job 没有写见证** → `规则怪谈·每日上传` 报 verified=0 而汇报里写着「已上传 12 章」。这类轮次只能读它的自述，**不能**用它来判差货。
- 论文里的 `duplicate submission` / `reported-count error` 本审计器**还没实现**（存量 work-unit 集合为空）。

---

## 四、负控（`scripts/termination_gap_negative_test.py`，30 项）

负控是**本技能最值钱的部分**：一个只会报「一切正常」的审计器，可能只是没在读数据。

一次负控 + 一次真数据跑，抓出 **6 个真 bug**（全部已修，负控 30/30 PASS）：

| bug | 症状 | 修法 |
|---|---|---|
| 40 字符窗口跨行读 | `每日创作 8 章\n- 全书目标 700 章` 被判「有全书目标」→ 目标变 `None` | 改成**句级**作用域（按 `。；\n` 切） |
| 重试预算被当交付物 | `每个主题最多 3 次尝试` → target=3 → 每次研究都成了 `SHORTFALL_SILENT` | 加 `_BUDGET_DISQUALIFIERS`，且只在**邻近 12 字符**内判（句级会把无关的"不超过500字"也算进来） |
| 流程指引被当目标 | `深入 2-3 个关键页面` → target=2 | 干脆**删掉这个 pattern**：那是流程深度，不是可交付计数 |
| 「报了具体小数字」不算披露 | `已完成 3 章`（target 8）→ `SHORTFALL_SILENT`（冤枉） | `_partial_count_seen` 归入 disclosure |
| 单位没有模型却照报差货 | `3-5 条核心资讯` → 0 verified → 说它差货 | 新分类 `NO_UNIT_MODEL`：**没有写→验模型就不给结论** |
| 哨兵文本被当 agent 沉默 | harness 丢的轮次写死 `Your request was not processed…`（本机 171 行）→ 算成 agent 没披露 | 哨兵 → `BUDGET_STOP` |

> ★ **方法论**：`_is_full_claim` 的方向**连写反一次**（`for …: return False` 与 `_partial_count_seen` 同义反复）→ 只能靠**构造已知答案的 fixture** 抓。
> 判据类函数必须对着 `[全claim, 部分claim, 无claim]` 三种已知形状各验一遍，不能只验一种。

---

## 五、用法

```bash
# 全部（默认最近 80 轮），表格 + 汇总
python3 scripts/termination_gap_audit.py

# 只看某个 job
python3 scripts/termination_gap_audit.py --job 规则怪谈 --limit 200

# 机器可读
python3 scripts/termination_gap_audit.py --limit 250 --json

# 负控（改任何规则前先跑）
python3 scripts/termination_gap_negative_test.py
```

要接到别的环境：只改 `--db` / `--jobs` 两个参数；写工具的路径正则 `UNIT_PATH_RE`、验证器命令正则 `VERIFIER_CMD_RE`、PASS 标记 `PASS_MARKERS` 是三个必须先本地化的点（不同 harness 的 PASS 文案不一样）。

## 六、设计准则（要建终止门禁时照抄）

1. **停止权不给政策网络**。agent 只能**提议**停止，确定性验证器对照合同 + 只读账本判完才放行（arXiv:2608.23623）。
2. **门禁必须拦在「最终动作」上**：`completion-gated`（只拦「声称完成」）在 DataOps-lite 上完成 0 个实例；**要拦的是「还没够数就退出」**（backlog-tracking，25–50%）。
3. **任务可计数是前提**：先在 prompt 里把「交付 N 个 什么东西」写清楚，否则 67% 的轮次无法审计。
4. **验证与执行分开记账**：只有验证器返回的 PASS 才算，写过了不算、调过验证器不算。
5. **别用 LLM judge 做假成功主检测器**：用轻量词面/结构检测器做 triage，LLM 只做复核（AUROC 对比见上表）。
6. **单位没有模型时拒答**，不要输出 `SHORTFALL_*`（假指控比漏报更贵）。
