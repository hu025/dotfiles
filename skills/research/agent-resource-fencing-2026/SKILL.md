---
name: agent-resource-fencing-2026
description: 跨job共享资源的围栏租约层——per-job锁管不了「不同job写同一文件」，本技能给出fencing token + 原子写 + 审计器，含本机实测的91%写丢失缺陷
version: "1.0"
author: saber
tags: []
related_skills: ["autonomous-self-improvement", "agent-scheduling-reliability", "agent-correlated-failure-2026"]
---

# 跨 job 共享资源的围栏租约层（agent-resource-fencing-2026）

## 核心问题：per-job 锁不等于互斥

Hermes 的 cron 调度器有「already running — skipping」保护，但它**按 job_id 生效**：
只防止**同一个 job** 与自己重叠，**完全不管两个不同的 job 同时写同一个共享资源**。

本机 8 个 agent 型 cron job 实测：

| 共享资源 | 争用 job 数 | 保护状态 |
|---|---|---|
| `self-improvement/logs/learning_<date>.json` | 4 | **无** |
| `self-improvement/logs/improvements_<date>.json` | 4 | **无** |
| `self-improvement/logs/success_<date>.json` | 4 | **无** |
| `self-improvement/logs/failure_<date>.json` | 4 | **无** |
| `~/.hermes/skills/` | 2 | **无** |

还有 `research_queue.json`（314KB，被 `research_loop.py` 每2小时重写）和 `~/dotfiles` git 仓库。

## 本机实测的缺陷（不是推测）

`agent_core.py` 的 `record_learning` / `record_improvement` / `record_success` /
`record_failure` 全是**无锁的 read-modify-write**：

```python
data = read_json(log_file, [])      # 读
data.append(entry)                   # 改
write_json(log_file, data)           # 写（非原子 truncate+write）
```

实测（`verify_fencing_cures_race.py`）：

| 并发度 | 朴素 RMW 落地 | 丢失 | 崩溃 |
|---|---|---|---|
| 32 | 3~21 / 32 | **34%~91%** | 2~11 个 `JSONDecodeError` |
| 6（314KB 队列文件） | 1 / 6 | **83%** | 读者撞 `JSONDecodeError` |

**崩溃原因是读到半截文件**：`write_text()` 是 truncate + write，不是原子替换，
并发写者之间、以及并发读者与写者之间都能看到撕裂的 JSON。

## 生产修复已落地（2026-12-28 04:11 实测验证）

上面的缺陷**不是纸面分析，已经修掉了**。修复后重新压测：

```
基线 32并发 → landed 21/32, LOST 11 (59.4%), crashed 5
修复 32并发 → landed 32/32, LOST  0 ( 0.0%), crashed 0   ✅
agent_core.py 生产路径 32并发 → landed 32/32, LOST 0, rc 全 0 ✅
```

改动落在 `agent_core.py` 和 `research_loop.py`（两份都已在 `~/dotfiles` 仓库内）：

| 位置 | 改动 |
|---|---|
| `write_json()` | `write_text()` → **tmp 文件 + `os.replace()` 原子替换**（`os.fsync` 后替换） |
| 四个 `record_*()` | 走 `_locked_append()`：跨进程 `O_CREAT\|O_EXCL` 锁把「读-改-写」**整段串行化** |
| `research_loop.py` | 同样改成原子写 |

**锁的策略是「等待」不是「拒绝」**——追加型日志拒绝写者=丢记录，
是 fail-closed，比不锁更糟。锁超时（默认 60s）后**放行而不是丢弃**，
因为原子写仍然保证文件不会撕裂，最坏情况只是丢一次更新，不是文件损坏。

```python
class _file_lock:
    """Cross-process advisory lock via O_CREAT|O_EXCL.

    Stale locks (owner pid gone) are reclaimed. If the lock is held longer
    than the deadline we proceed WITHOUT it rather than lose the work -- the
    atomic write still prevents a torn file, so the worst case is a lost
    update, not a corrupt file.
    """
```

僵锁回收靠 `/proc/<pid>` 存在性判断（Linux 特有）。

## 为什么「加个锁」不够：租约只是建议

租约（lease）只保护**开始动手的权利**，不保护**写入的正确性**。
持有者如果被暂停超过 TTL 再醒来，它仍以为自己拥有资源，照写不误。

**围栏令牌（fencing token）** 把判定权移到资源一侧：
- 每次授予租约发一个**只增不减**的令牌
- 每次写都带上令牌
- 资源记住见过的最高令牌，**拒绝更低的令牌**

```
t=0.0  A 拿到租约 token=1，被暂停
t=2.2  B 拿到租约 token=2，写入成功，fence=2
t=3.0  A 醒来，写入 token=1 → 被拒绝（1 < 2），改了 0 行
```

> 关键细节：**比较和写入必须在同一步**。SELECT fence 再 UPDATE 分两步做，
> 实测低令牌赢了 790/2000 轮；单条 `UPDATE ... WHERE fence <= $token` 赢 0 轮。
> 另一个细节：**新持有者必须先出示令牌再读资源**，
> 否则老持有者醒来时可能读到两代内容混合的结果。

## 何时需要围栏，何时不需要

| 场景 | 需要？ | 策略 |
|---|---|---|
| 两个 job 写同一个**追加型**日志 | 是 | `wait>0` **排队等待**，不能拒绝（拒绝=丢记录） |
| 两个 job 抢同一个 **git push / 平台上传** | 是 | `wait=0` **直接拒绝**（重跑本身就是伤害） |
| 同一 job 与自己重叠 | 否 | 调度器已经管了 |

**这轮踩过的坑**：第一版实现只有「拒绝」语义，结果 32 并发下 19 条记录被拒——
文件没坏，但**工作被饿死**（fail-closed）。对追加型日志这是错的取舍，
必须加 `wait` 让写者排队。**保护动作不能设计成「把活儿丢掉」。**

## 工具

### `resource_lease.py` —— 带围栏的资源租约

```bash
S=~/.hermes/skills/research/agent-resource-fencing-2026/scripts/resource_lease.py

# 1) 拿租约（拿不到就退出码 3）
python3 $S acquire <resource> --ttl 300 --wait 0

# 2) 带令牌写（原子替换 + 围栏校验）
python3 $S fenced-write <resource> --fence <F> --holder <H> --target <file> --content-file <f>

# 3) 释放
python3 $S release <resource> --holder <H>

# 或者一条命令包住整个操作
python3 $S guard <resource> --ttl 300 --wait 0 -- <命令...>
```

退出码：`0` 成功 / `2` 用法错 / `3` 忙（租约被别人持有）/ `4` 被围栏拒绝（令牌过期或持有者不符）。

### `cron_resource_audit.py` —— 跨 job 资源争用审计

```bash
python3 ~/.hermes/skills/research/agent-resource-fencing-2026/scripts/cron_resource_audit.py
```

输出：agent job 数、共享资源清单、哪些没保护、naive-RMW 文件清单。

### 验收脚本（改完必须跑）

```bash
python3 .../test_resource_lease.py       # 35 项负控
python3 .../test_cron_resource_audit.py  # 14 项负控
python3 .../verify_fencing_cures_race.py # 证明修法有效
```

## 写审计器的坑（这轮实际踩到）

1. **字面路径匹配会假阴性。** prompt 里写的是**工具**不是它最终写的**文件**。
   两个 job 都写 `agent_core.py learning` → 实际都写 `logs/learning_<date>.json`。
   必须建模「有效资源」（`WRITER_ALIASES` / `TREE_ALIASES`）。
2. **别名解析必须在状态文件过滤之前。** 先过滤 `.py` 会把最重要的别名源全滤掉
   → 审计器报告「0 共享资源」，而机器上明明有 4 个 job 争同一份日志。
3. **别名的键必须是绝对路径。** prompt 里的 `~/...` 会先被规范化成绝对路径，
   用 `~/` 当键永远匹配不上。
4. **审计器必须能扛坏输入。** 负控里塞了一个损坏的 jobs.json，
   第一版直接 `JSONDecodeError` 崩掉——**崩掉的审计器和「没发现问题」无法区分**。

## 通用教训

> **「有 per-job 锁」不等于「有互斥」。** 互斥的作用域必须和资源的实际作用域对齐。
>
> **保护动作不能是「把活儿丢掉」。** 拒绝一个写者保护了文件，却丢了记录——
> 对追加型资源是 fail-closed，比不保护更糟。要区分「排队等待」和「直接拒绝」。
>
> **审计器是判定器，判错会给出看起来很权威的错误结论**，所以必须像
> `quota_breaker_negative_test.py` 那样对它本身做负控。

## 来源

- https://katabench.com/blog/fencing-tokens-distributed-locks —— 围栏令牌的核心论证 + 790/2000 轮实测
- https://www.thedevjags.com/daily/2026-10-24 —— 「没有围栏令牌的租约只是一句礼貌的建议」
- https://rapidclock.github.io/distributed-systems/consensus/locks-and-leases/ —— 租约从「发出请求前」起算；新持有者先出示令牌再读
- https://github.com/OneUptime/blog/blob/master/posts/2026-08-30-prevent-overlapping-rundeck-scheduled-job-executions/README.md —— 「single execution 只是 per-job guard，跨 job 需要 resource-scoped lock」
- https://github.com/gke-labs/kube-agents/blob/main/agents/platform/cron/README.md —— 「per-job lock 是 per profile 的，管不了跨 job 争用」
- Martin Kleppmann, *How to do distributed locking* —— etcd 官方「锁 API 不能单独作为互斥机制」
