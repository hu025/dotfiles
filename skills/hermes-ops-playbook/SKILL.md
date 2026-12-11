---
name: hermes-ops-playbook
description: Hermes 运维手册：gateway 重启/投递/压缩/巡检/state.db/人格配置。
version: 1.0.0
author: Luna
license: MIT
metadata:
  hermes:
    tags: [hermes, ops, gateway, cron, troubleshooting]
    related_skills: [hermes-agent, system-status-check]
---

# Hermes 运维手册

## When to Use

- gateway 需要重载配置、改模型、改 provider
- cron 投递静默丢失、deliver 写裸平台名不生效
- 压缩辅助模型上下文不足、自动压缩触发过早
- 健康巡检误报「已修复」或漏报真问题
- state.db 膨胀、需要清理会话

## gateway 优雅重启（比 /restart 更好用）

systemd user unit 的 `ExecReload=/bin/kill -USR1 $MAINPID`，所以：

```bash
systemctl --user reload hermes-gateway.service
```

→ 触发 SIGUSR1 → gateway 打印「performing a graceful gateway restart —
drain active turns, exit, supervisor relaunches」。

- MainPID **不变**、不杀进程
- 当前 turn 跑完才切（deferred，最多等 1800s）
- watchdog 会在退出后 `systemctl --user restart` 拉起来
- 副作用：draining 期间新通知会被丢
  （`Watch notification not admitted ... runtime_draining`）

**所以改完 config.yaml 可以自己 reload，不用让用户发 `/restart`。**

## gateway 进程内无法重启自身

在 gateway 进程内执行 `pkill -f hermes` 会被**自身 fork-detonation 拦截**：
SIGHUP/SIGTERM 沿进程组传播，工具进程会先被 SIGTERM kill（exit -15），
网关报「Gateway is draining」拒绝新请求 30+ 秒。

`pkill` 也会被拦截报 "cannot restart/stop gateway from inside the gateway process"。

**修复路径**：用 Gateway API（curl :8642）从外部验证，无需重启就能用
`hermes update --check`；真要重启必须从独立 shell 跑 `hermes gateway restart`。

## 多渠道投递

cron 的 `deliver` 写**裸平台名**（origin / feishu / weixin）时，必须在
gateway 的 env 文件里给每个平台设 home channel，否则解析不出 chat_id
会**静默丢投递**（已设好 qqbot / feishu / weixin 三个）。

微信 home channel 必须是用户侧 `@im.wechat`，不能填机器人自己的 `@im.bot`。

### 微信（iLink）无法接收无人值守主动推送 — 架构限制

发送用与最后一条入站消息绑定的 `context_token`，过期就报
`ret=-2 prepare failed`（用户须先给机器人发消息）。

→ 回复能送达，**cron 主动推送必失败** → deliver 里绝不要带 `weixin`，
否则整个 job 判 `delivery_failed`（哪怕其他目标成功）。

**用 `deliver=origin,feishu`。**

### 验证投递成功

不能只看 `last_status=ok`，要同时看
`last_delivery_error` / `last_delivery_queued` / `last_delivery_unverified`
**三者都为 None**。

日志侧 `grep 'Sending response|send failed'`。

## 压缩辅助模型必须 ≥ 主模型阈值

主模型 minimax-m3 实际 ctx = **1,048,576**
（`agent/model_metadata.py` 的 `DEFAULT_CONTEXT_LENGTHS`：minimax-m3=1M，
minimax=204800）。

阈值 = 1,048,576 × 0.55 = **576,716**。

auxiliary.compression 原用 MiniMax-M2.7（204,800）→ Hermes 每 session 自动
降阈值到 204,800，**静默在主模型 20% 容量就压缩**而非 55%。

已改为 MiniMax-M3（1,048,576）。

> 警告文案里 576,716 = 主 ctx × 阈值，可用这个数反推。

**验证**：`agent.model_metadata.get_model_context_length`。

**改 config.yaml 必须文本级替换**（`safe_load`/`safe_dump` 会破坏脱敏凭据）。

## 健康巡检「已修复」判定

per-session-start 触发的警告（如压缩模型上下文不足）**不能只看
「最近一次告警距今多久」**——修好重启后 24h 窗口里的历史告警会一直误报。

正确做法：**比较 gateway 启动时间与最后告警时间**，启动时间更新 = 已在新
进程加载新配置 = 已修复。

已实现在 `health_check.py` 的 `_gateway_start_time()`。

## state.db 维护

文件在 `~/.hermes/state.db`。

```bash
# 删结束态
hermes sessions prune --source X --before <time> --yes      # 开放态会跳过
hermes sessions delete <id> --yes                          # 开放态逐个删，约1.5s/个
```

**批量删**直接 SQL（快百倍）：
```sql
DELETE FROM sessions/messages WHERE session_id=?
```

**瘦身**：
```bash
hermes sessions optimize-storage --no-vacuum --yes --force   # 重建FTS索引
hermes sessions optimize --force                            # VACUUM
pragma wal_checkpoint(TRUNCATE)                             # 让 du 看到真实值
```

- gateway 持有 DB 时需 `--force`
- VACUUM 期间报 `database is locked` 属正常
- 诊断：`sqlite3 state.db "SELECT name,SUM(pgsize)/1048576 FROM dbstat GROUP BY name"`

**孤儿行**：SQLite `foreign_keys` 默认 OFF，hermes_state_schema.py 重建时显式
关掉 → `session_model_usage` 在 session 被删后残留：

```sql
PRAGMA foreign_keys=ON;
DELETE FROM session_model_usage WHERE session_id NOT IN (SELECT id FROM sessions);
```

旧备份 `state.db.prunebak` / `backups` / `manual` 可再省 2.4GB。

## 人格配置位置

- **人格文本**：`~/.hermes/SOUL.md`（每次会话开始时读入 system prompt）
- **界面皮肤**：`~/.hermes/skins/<name>.yaml`，config.yaml 里 `display.skin` 指定

改完这两处要让用户发 `/restart`（gateway 优雅重载）才生效。

> 但**已存在的长驻 session**（如 QQ 上跑了几个月的 session）即使重启 gateway
> 也保留旧 system prompt——必须让用户在对应平台发 `/new` 才会新建带新人格的
> session。

## Cron job drift 根因

`hermes config set/get` 任何操作（含 fallback）会触发 runtime 检测模型漂移，
导致 unpinned cron skip。

**修复**：所有关键 cron 用 cronjob 工具管理，**改模型前先 pause cron**。

## ruamel.yaml 修复经验（2026-10-15）

hermes-agent 源码 `pip install -e` 会重装包，可能使原本好的依赖重新 import 失败。

**根因**：`~/.local/lib/python3.14/site-packages/ruamel.base-1.0.0-py3.4-nspkg.pth`
这个 pth 文件在 import 时创建了空 namespace package `ruamel`，遮蔽了
site-packages 里的 `ruamel/yaml/` 子模块。

**修复**：删掉该 pth 文件即可。

**症状**：所有 Cron worker 立即报 `ModuleNotFoundError: No module named
'ruamel.yaml'`，`hermes config` 相关命令超时。
