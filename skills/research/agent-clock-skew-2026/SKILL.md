---
name: agent-clock-skew-2026
description: Use when auditing or designing agent deadlines, retries, leases, TTLs, or cron scheduling. Trigger: "clock skew", "wall clock", "monotonic", "time jump", "NTP step", "retry stranded", "lease expiry", "timeout never fires", "CLOCK_REALTIME", "deadline_clock".
version: "1.0"
author: saber
tags: [research, reliability, distributed-systems, time]
related_skills: [agent-engineering/agent-scheduling-reliability, research/agent-observation-fidelity-2026, research/agent-commit-guard-precision-2026]
---

# Agent 时钟偏斜层 —— 把「过了多久」和「几点几分」分开

## When to Use

- 审计任何**用时长做判断**的代码：deadline / 超时 / 重试间隔 / 租约有效期 / TTL / 缓存新鲜度 / cron 补偿窗口。
- 设计跨进程、跨重启的「什么时候可以再做」语义。
- 出现「超时没触发」「重试被卡住」「租约提前失效」这类**静默**症状时。

## When NOT to Use

- 只是想让人看到一个日期/时刻（对人说时间、对接外部权威的过期时间戳）→ **壁钟是对的**。
- 只是排日志顺序（不参与任何决策）→ 壁钟可以用。

## 1. 核心规则（一条）

> **「过了多久」用单调钟；「几点几分」用壁钟。**
> 两者永远不要混算。

| 你在算什么 | 该用 | 例子 |
|---|---|---|
| 本进程内的**时长 / 倒计时 / 超时预算** | 单调钟 `time.monotonic()` | `deadline = monotonic() + 30` |
| **重试退避 / 租约剩余时长** | 单调钟 | `next_retry = monotonic() + backoff` |
| **给人看的日期时刻** | 壁钟 `time.time()` / `datetime.now()` | 日志时间戳、报告里的「3 月 5 日」 |
| 与**外部权威**（服务器签发的 token 过期时间）比较 | 壁钟 + 显式时区 | `token_expires_at`（服务器给的绝对时刻） |
| 跨机器传**截止时间** | 传**剩余时长**，不要传绝对时间戳 | gRPC timeout header 传 duration |

**为什么**：壁钟会被 NTP 修正、管理员手动改、VM 从快照恢复、宿主机时钟错误**阶跃**。
每次阶跃都让「用壁钟算出的时长」瞬间失真，而且**不报错**。

本机 `hermes_time.deadline_clock()` 就是本项目提供的单调钟封装
（Linux 优先 `CLOCK_BOOTTIME`，含 suspend 时间；跨平台）。

## 2. 三种失效形状（本机脚本已复现）

`scripts/clock_step_simulation.py` 用**注入时钟**（不碰真机时钟）复现：

| 形状 | 壁钟行为 | 单调钟行为 |
|---|---|---|
| **向前阶跃**（NTP 校正 +60s） | 超时**提前触发**（假超时）——只干了 20s 就被判超时 | 正常，到点才触发 |
| **向后阶跃**（管理员改回 -60s） | 超时**永不触发**——比预算多跑 70s，**无任何报错** | 正常 |
| **时钟冻结**（VM 快照 / 挂起 / 时间守护进程坏掉） | 重试**被搁浅**——125s 真实时间过去仍不合格（microsoft/Agensh#36） | 正常 |

> **向后阶跃是三种里最危险的**：向前阶跃至少会报错（虽然报的是错的），
> 向后阶跃让**本该兜底的保护机制静默失效**。

## 3. 三条不要做的事

1. **不要只换成 `time.monotonic()` 就完事。**
   单调钟的**起点未定义**，跨进程、跨重启无意义。
   持久化的截止时间必须带**绝对时刻**（+ 显式时区），本地等待时长重启后重算。
2. **不要把绝对时间戳跨机器传。**
   下游用**自己的**壁钟比你的时间戳 → 时钟差直接变成预算误差。
   要么传剩余时长（gRPC 的做法），要么让**持有资源的服务端**判定过期。
3. **不要相信「有 NTP 就没问题」。**
   NTP 只把偏差**变小**，不消除阶跃、闰秒、挂起、VM 快照恢复。
   论文（arXiv:2604.21361）实测：**3ms 以内无因果违例，5ms 就开始出现**——
   系统功能仍然完全正常，只有可观测性悄悄变错。

## 4. 租约（lease）是最容易出事的地方

- 租约**授予方发一个时长**，持有方收到后**自己起单调计时器**，
  到期前留安全余量停止动作。
- 每次写入带 **fencing token**，存储端拒绝「已失去租约的持有者」。
  时钟误差属于**余量**，不属于**正确性论证**。
- 本机有现成的 fencing 机制可参考：`cron/scheduler.py` 的 `fire_claim_fence`。

## 5. 本机实测（2026-12-31）

审计器 `scripts/clock_skew_audit.py` 扫 `~/.hermes/hermes-agent`：

| 指标 | 值 |
|---|---|
| 扫描文件 | 4144 |
| 含时钟调用的文件 | 1046 |
| 命中作用域 | 155 |
| **finding 合计** | **163**（SEVERE 160 / MEDIUM 3） |
| 涉及文件 | 122 |

按形状分：W2 跨进程持久 stamp 114 / W1 同域双壁钟读数 29 / W3 绝对壁钟 deadline 20。

**最高危的几处**（都是**跨进程**的，后果落在别的进程上）：

| 位置 | 形状 | 后果 |
|---|---|---|
| `persistence/sqlite/authority/coordination.py:254,315,337` | W3 | **压缩锁 / turn 租约**的有效期用壁钟写库；时钟回拨 → 租约被无限延长；时钟前跳 → 活着的持有者被判过期，**被别人抢占** |
| `cron/executions.py:549,616` | W2 | handoff 宽限期（30s）用壁钟比对库里的 `handoff_started_at` |
| `tools/mcp/schema.py:447` | W2 | MCP schema 缓存 TTL 用壁钟比对**落盘**的 `written_at`；时钟前跳 → 全部缓存同时失效（重复拉取风暴） |
| `tools/mcp/events.py:287` | W3 | 事件订阅刷新重试用**绝对壁钟** `next_due`——**正是 Agensh#36 的模式** |
| `tools/browser_harness_lease.py:211` | W2 | 浏览器 daemon 空闲回收比对文件 `mtime` 与壁钟 |
| `tools/connectors/mcp.py:190,331` | W3 | MCP prepare / 连接等待用壁钟 deadline |
| `agent/auxiliary_client.py:3097` | W3 | 辅助模型调用的 `expires_at` 用壁钟 |
| `gateway/run_shutdown.py:609` | W3 | 关机冻结宽限期用壁钟 deadline |

**本机时钟健康度**（实测）：`systemd-timesyncd` active、NTP=yes、NTPSynchronized=yes、
时区 Asia/Shanghai、`RTCInLocal=no`。偏差 ~18ms、根距离 43ms。
→ **本机当前没有发生阶跃**，这些是**结构性脆弱**，不是正在发生的故障。
> **区分「结构性脆弱」和「正在发生的故障」很重要**：前者是待修的隐患，后者要立刻处理。
> 本机 journaI 里查不到任何真实时钟阶跃记录。

**已做对的地方**（不要动）：
- `hermes_time.deadline_clock()` —— 进程内到期钟，Linux 走 `CLOCK_BOOTTIME`。
- `agent/fallback_cooldown.py`、`agent/chat_completion_helpers.py` 的退避冷却 —— 用 `deadline_clock()`。
- `gateway/bot_loop_guard.py`、`plugins/platforms/teams/adapter.py` —— 用 `deadline_clock()`。
- `plugins/platforms/matrix/adapter.py` —— **自带时钟偏斜探测器**（连续 3 次一致的偏移就告警并提示 `timedatectl set-ntp true`）。这是本机唯一的偏斜检测实现，可以照抄它的判据（**偏移量必须一致**，否则只是回填数据）。
- `agent/account_usage_cache.py:239` 的**混合模式**：
  `datetime.now(UTC) + timedelta(seconds=mono_a - mono_b)` —— 时刻是壁钟（对，要跨进程）、时长是单调钟（对）。**这是推荐写法。**

## 6. 审计器用法

```bash
# 审计（默认打印人类可读报告）
python3 ~/.hermes/skills/research/agent-clock-skew-2026/scripts/clock_skew_audit.py \
        --root ~/.hermes/hermes-agent

# JSON（给下游统计用）
python3 .../clock_skew_audit.py --root ~/.hermes/hermes-agent --json
```

### 三种形状

| kind | 代码形状 | 失效方式 |
|---|---|---|
| `W1_elapsed_two_wall_stamps` | `t0 = time.time()` … `time.time() - t0 > budget` | 前跳→提前触发；后跳→永不触发 |
| `W2_persisted_stamp_ttl` | `time.time() - row["expires_at"]` | 跨进程 stamp 在时钟一动就失去意义 |
| `W3_absolute_wall_deadline` | `deadline = time.time() + 30` | 前跳→假超时；后跳→保护机制静默失效 |

### 审计器的设计要点（踩过的坑）

1. **必须用 AST，不能用字符串匹配。**
   源码的 docstring / 错误消息里出现 "timeout" "content" "expiry" 会造成假阳性
   （同一个坑在 commit-guard 审计器上踩过一次）。负控里有专门一条断言。
2. **必须做作用域内的数据流分析，不能只看「这行有没有 `time.time()`」。**
   第一版把 `now = time.time()` 全报成 deadline → **373 条 finding，90%+ 是假阳性**。
   改成按作用域追踪「这个变量的值来自哪个钟」之后降到 163 条。
3. **`now = time.time()` 本身不是 finding** —— 它只是取时刻。
   只有当它被**减去**（算出时长）或**加上**（建绝对 deadline）时才是。
4. **操作数是「时长」还是「时刻」必须分清**：
   `time.time() - max_age_seconds` 算的是**截止时刻**（对的用法），
   `time.time() - row["expires_at"]` 算的是**经过时长**（错的用法）。
   靠**命名后缀**区分（`_seconds` / `_ttl` / `_grace` → 时长；`_at` / `_ts` → 时刻）。
   这是第一轮真实数据里 **4 条假阳性**的来源。
5. **右操作数可能是 `float(...)` 包起来的**：
   `time.time() - float(row["handoff_started_at"])` —— 不解包 `float()` 会**漏报**
   `cron/executions.py` 这个真实站点。
6. **右操作数也可能是属性/下标**：`row.expires_at` / `row["expires_at"]`，
   不能只处理裸 `Name`。
7. **严重级由「同一作用域里有没有独立守卫」决定**，不由站点名字决定：
   有 pid 存活检查 / 文件锁 / 指纹校验 → MEDIUM；没有 → SEVERE。
   假守卫（又一层壁钟运算）不算守卫。

### 负控（改审计器后必须跑）

```bash
python3 ~/.hermes/skills/research/agent-clock-skew-2026/scripts/clock_skew_negative_test.py
```

24 项断言，**两层缺一不可**：
- **L1 构造反例**：10 个片段，每个要么必须报、要么必须不报
  （含混合模式、时长操作数、`deadline_clock()`、prose 里的 timeout）。
- **L2 变异真实数据**：拿**真实文件**改坏一个钟调用 → 审计器必须反应。
  只跑 L1 只能证明分类逻辑对，**证明不了审计链路是通的**。

另有 5 条**不变量**（不是针对某个已知 bug 的特制断言）：
I1 每个 W2 的操作数名必须读起来像时刻 / I2 没有 finding 指向时长操作数 /
I3 **已知真件必须被检出**（`tools/mcp/schema.py`、`cron/executions.py`、
`persistence/sqlite/authority/coordination.py`）/ I4 无钟调用的语料必须 0 finding /
I5 严重级只能是 SEVERE/MEDIUM。

## 7. 修的时候怎么修（按优先级）

1. **同进程内的时长** → 换成 `time.monotonic()`（或本项目的 `hermes_time.deadline_clock()`）。
   这是最安全的一类改：语义完全不变，只是换了个钟。
2. **跨进程的 stamp** → 要么
   (a) 存**绝对时刻 + 显式时区**，比较时用同一个时区语义；要么
   (b) 存**剩余时长**，让接收方自己起单调计时器；要么
   (c) 加**钳制**：读到的 stamp 若落在「不可能区间」（比现在晚超过一个 TTL 上限），
      视为过期并重基（Agensh#36 的建议之一）。
3. **绝对 deadline** → 进程内改单调钟；跨进程改「时刻 + 时区」或「剩余时长」。
4. **租约** → 授予方发时长，持有方自己计时，写入带 fencing token。
5. **加检测**：像 matrix adapter 那样，连续多次出现**一致的**偏移就告警。
   偏移量必须一致才能判定——否则只是正常的数据回填。

> **修不动的也要先记下来**：本机 163 条 finding 里，有些是上游 Hermes 的代码，
> 本项目不该直接改。**审计器的产出是「清单」，不是「自动修复」。**

## 8. 通用教训

- **「时区错位」和「时钟阶跃」是两个不同的问题。**
  前者是**解释**问题（同一时刻的两种写法），本机 `cron/jobs.py` 的
  `_stored_wall_clock_is_future` / `_timezone_offset_mismatch` 处理的就是它；
  后者是**物理**问题（钟真的动了）。前者修好了后者照样炸。
- **审计「时间」类代码，最容易犯的错是把「取时刻」当成「算时长」。**
  必须追到「这个值被怎么用」。
- **静默失效比崩溃危险。** 向后阶跃让超时保护静默消失，没有任何告警——
  这类问题只能靠**代码审计**发现，不能靠等它爆。

## 9. 来源

- microsoft/Agensh#36 —— *Wall-clock jumps can strand failed events or stop retries*
  https://github.com/microsoft/Agensh/issues/36
  （含 forward-jump + correction、frozen clock 两个可复现剧本，以及
  「用 attempt 次数 + 配置的 backoff 表达重试意图」「检测大跨度前后跳并重基」
  「钳制 `next_retry_at`」三条修法）
- arXiv:2604.21361 —— *Time, Causality, and Observability Failures in Distributed AI Inference Systems*
  https://arxiv.org/abs/2604.21361
  （3ms 无因果违例 / 5ms 出现；Kafka 与 ZeroMQ 一致；违例会随时间漂移动态变化）
- Belgavi —— *Measure Timeouts With a Monotonic Clock*
  https://aicassindra.com/blogs/distributed/monotonic_clock_timeouts.html
  （含可运行的 fixture、租约/fencing 模式、跨服务传剩余时长、Go 的单调读数被
  序列化后丢失的坑、挂起场景 CLOCK_MONOTONIC 不计挂起时间）
- DistillSys —— *Time & Ordering*
  https://navant.dev/topics/foundations/time-ordering/
  （物理钟 / 逻辑钟 / 全序三者的取舍表）
- eduKate —— *Agent Clock Skew: Wall Time, Monotonic Deadlines and Lease Safety*
  https://edukatesg.com/2026/10/25/how-superintelligence-works-agent-clock-skew-monotonic-deadlines-lease-safety/
  （三个问题三套答案：人看的时刻 / 本地倒计时 / 权威端判定）
- arXiv:2609.34376 —— *Assurance-Aware Semantic Scheduling*（相关：证据新鲜度与
  截止期约束）https://arxiv.org/abs/2609.34376

## 10. 脚本

| 脚本 | 作用 |
|---|---|
| `scripts/clock_skew_audit.py` | AST 审计器，输出 163 条 finding |
| `scripts/clock_skew_negative_test.py` | 24 项负控 + 变异测试（改审计器后必跑） |
| `scripts/clock_step_simulation.py` | 注入时钟复现 6 个场景（3 种失效 + 3 个对照） |

部署位置：`~/dotfiles/skills/research/agent-clock-skew-2026/`（源）
→ `~/.hermes/skills/research/agent-clock-skew-2026/`（运行时真相）
