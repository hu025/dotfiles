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

### ★ 改脚本的 docstring/字符串前缀后，py_compile 通过 ≠ 脚本正常（2026-12-15 自踩）

为消一个 SyntaxWarning（`\s` 未转义），把脚本的**外层 docstring 结尾误改成 `r"""`**，
结果整个模块变成一个巨大字符串，**所有代码被注释掉**。

**`py_compile` 不会报错**——「单个字符串表达式」是完全合法的 Python 语法，编译绿灯，
但脚本运行时什么都不干。**静默损坏，最阴。**

**修法**：
1. 改完必须做 **AST 结构验证**（顶层不能只剩一个 Expr）：
```bash
python3 -c "import ast; t=ast.parse(open('SCRIPT.py').read()); \
print([type(n).__name__ for n in t.body])"
```
顶层只有 `['Expr']` = 模块被当成字符串了。
2. **必须实跑一次**看真实输出，不能只看编译结果。
3. 改 `"""` → `r"""` 时区分**外层模块 docstring** 和**内层字符串字面量**；
   内层普通字符串里的 `\s` 要双写成 `\\s`，而不是给它加 r 前缀。

### ★ 消 SyntaxWarning 的正确做法：改字面量前缀，不要动外层 docstring

`\s` `\d` `\[` 这类未转义序列在**普通字符串**里会告警。修法按位置分两种：

- **内层普通字符串**里的 → 把内容里的 `\` 双写（`\\s`）。**不要**给整段加 r 前缀。
- **外层模块 docstring** 里的 → 可以整体加 `r` 前缀。

★ **搞错位置的后果**：给外层 docstring 的**结尾**加 `r` 前缀，会让整个模块变成字符串。
所以改完必须跑上面的 AST 验证。

### ★ 探测/验证脚本要放 ~/.hermes/scripts/，不要留在 cache/scratch

`~/.hermes/cache/scratch` 的条目 **24h 会被清理**。写好的验证脚本要移到
`~/.hermes/scripts/`，并在技能的 SKILL.md 里写清调用方式（含解释器路径）。
解释器要自己确认 playwright 在哪：Hermes 自己的 `.venv` **没有** playwright，
`~/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3.14` 和
`~/.agent-reach/tools/cloakbrowser/bin/python` 有。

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

## 主模型自动切换（主备模型配额池隔离时）

**MiniMax Token Plan 是按模型分池的**（2026-12-13 实测）：同一把 key 下，DeepSeek-Flash / MiniMax-M4 可用时，MiniMax-M3.1-Flash / M3 / M2.7 / M2.5 全部返回配额耗尽。**所以「主模型挂了但备模型能用」是常态**，探针必须探**当前主模型**，不能探别的模型。

**★ 配额耗尽有两种返回形态，都要认**（否则会把耗尽误判成「正常」）：
- anthropic 端点 → **HTTP 429**，`rate_limit_error`
- openai/v1 端点 → **HTTP 402** `insufficient_balance_error`，错误码 **2067**「已达到 Token Plan 用量上限」
- 另一形态：HTTP 200 但 `choices: null` + `total_tokens: 0`（chatcompletion_v2 的静默耗尽）
**只看 HTTP 码或 body 前 200 字符都会误判**——必须看 body 里的错误码/错误文案。

**两层机制，缺一不可：**
1. **Hermes 原生被动兜底**（已有，无需配置）：主模型撞 rate_limit/billing → 指数退避冷却 `60s→2min→…→最长4h`，冷却期间留在 fallback 链上，到期自动 `restore_primary_runtime` 切回。见 `agent/fallback_cooldown.py`。**缺点是要先撞一次墙才生效**，中间白烧 5 次重试 + 60s 退避。
2. **主动探测切换**（`~/.hermes/scripts/quota_circuit_breaker.py`，no-agent cron，每 15 分钟）：探主模型，连续 2 轮确认耗尽 → 改 `model.default` 切到备模型；恢复后连续 2 轮 → 切回。

**★ 改 `model.default` 不需要 reload gateway**：gateway 每轮 `resolve_runtime_with_fallback(_load_gateway_config())` 重新读配置，新会话立即生效。

**★ 防误判（改这套时必须保留）**：双端点交叉（anthropic + openai/v1）+ 连续 2 轮确认；**单端点失败一律判瞬时异常不切换**；只认配额类错误（Token Plan 用量上限 / insufficient_balance / 429 / 402），网络超时与 401 不触发切换（401 换模型解决不了，要报警）；切换后立即回读 `hermes config get model.default` 确认。
**★ 常态必须静默**：完全正常时 stdout 输出空串，否则 no-agent cron 每 15 分钟往 QQ 推一次「正常」会刷屏。

**★ `HEAVY_JOBS` 只列 agent 型（no_agent=False）任务**：no-agent 脚本任务不烧 LLM 配额，暂停它们是空操作。

## 杀后台进程：`pgrep -f` / `pkill -f` 会匹配到你自己

**机制**：`pgrep -f <pattern>` 匹配**完整命令行**，而你自己这条命令的命令行里就含 `<pattern>`
→ 进程把自己匹配上 → `kill` 把自己的 shell 打死，表现为整条命令被 SIGTERM（exit -15）。

```bash
# ✗ 自杀：pattern 出现在执行它的命令行里
pgrep -f "login_www_qr_frozen" | while read p; do kill $p; done
pkill -f "dy_loop"

# ✓ 用 ps + 过滤排除 awk/grep 自身
ps -eo pid,args --no-headers | grep -v " grep" | awk '$0 ~ /pattern/ && $0 !~ /awk/ {print $1}' \
  | while read p; do kill "$p" 2>/dev/null; done
```

⚠️ **也别用 `kill` 直接杀跑浏览器/服务的进程组**——它们会带崩同组的其它进程。
先 `ps` 确认 PID 列表再逐个杀。

### ★ quota_circuit_breaker 的 job_paused() 是坏的（2026-12-15 实锤，会永久卡住重任务 cron）

`~/.hermes/scripts/quota_circuit_breaker.py` 的 `job_paused()` 旧实现：

```python
blocks = re.split(r"\n\s{2}[0-9a-f]{12} \[", out)
for b in blocks:
    if b.startswith(job_id):   # ← 永远 False
```

**split 的分隔符把 job id 本身吃掉了**，切完每块开头是 `'paused]'`，
`startswith(job_id)` 永远不成立 → **`job_paused()` 对所有 job 都返回 False**。

后果（实测完整时间线）：
```
10:00  ⚠️ M3.1-Flash 配额耗尽（第 1/2 轮）
10:16  ✅ 切到 DeepSeek-Flash，暂停 3 个重任务 cron
11:30  ✅ 主模型恢复（1/2 轮）
11:45  ✅ 切回 M3.1-Flash，「已恢复 0 个重任务 cron」  ← ★ 卡死
```
- 暂停侧：`if not job_paused(jid) and pause(jid)` → `not False` 恒真 → **暂停正常**
- 恢复侧：`if job_paused(jid) and resume(jid)` → `False and ...` 恒跳过 → **永不恢复**

**症状**：熔断过一次之后，`规则怪谈·每日8章` 等重任务 cron **永久停在 paused**，
`hermes cron list` 显示 `[paused]`，`paused_reason` 为 None（因为熔断器 pause 时不写 reason）。

**修法**（已应用）：按行匹配 `^\s*<job_id>\s+\[(\w+)\]`；
且恢复侧**扫全量 HEAVY_JOBS**，不只依赖状态文件里的 `paused_jobs`（那份可能已被清空）。

**排查这类「job 自己停了」的标准动作**：
1. `hermes cron list` 看 `[paused]` 还是 `[active]`；
2. 查 `~/.hermes/cron/output/<job_id>/` 的历史输出，**熔断器每次运行都留档**，
   能直接看到「已暂停 N 个重任务 cron」「已恢复 N 个重任务 cron」；
3. 查 `~/.hermes/state/quota_breaker.json` 的 `paused_jobs` / `last_switch`；
4. ★ **熔断器恢复时如果报「已恢复 0 个」，就是踩了这个 bug**。

### ★ hermes cron list 的输出格式（2026-12-15 实测）

```
     4d64c92af127 [paused]
       Name:      规则怪谈·每日8章
```
- job id 行：**5 个空格**缩进 + id + 空格 + `[状态]`
- 状态取值：`paused` / `active` / `completed`
- 解析别用 `re.split` + `startswith`（见上条 bug）；用 `re.match(r"^\s*<id>\s+\[(\w+)\]", line)`

### ★ cron job 被自动暂停的两条路径（2026-12-15 定位）

1. **模型熔断器**：主模型连续 2 轮配额耗尽 → 切备模型 + 暂停 `HEAVY_JOBS`
   （= 所有 `no_agent=False` 的 agent 型任务）→ 恢复后自动 resume。
   本机 HEAVY_JOBS = `4d64c92af127`（规则怪谈）/ `63be879550de`（记忆系统）/ `e3901dd36115`（UAV）。
2. **备份/迁移**：`hermes_cli/backup_keep_host.py` 的 `_pause_store()`，
   reason 会写成 `"Paused by the transfer: resume it to run it here"`。
   **如果 `paused_reason` 是 None，多半是熔断器干的**（熔断器不写 reason）。

**分辨方法**：`paused_reason` 有值 → 备份迁移；`paused_reason` 为 None → 熔断器。

### ★ 升级期间被误暂停的 cron 要恢复（2026-12-15）

`hermes update` 会暂停受影响的 cron job，升级失败后**不会恢复**。
判断哪些被误伤：看 `paused_at` 是否落在升级操作的时间窗内，
再用升级前的 `jobs.json` 备份对比 `enabled` 字段。
恢复用 `cronjob_manage` 工具的 `action='resume'`（别手改 jobs.json）。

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

## 改 config.yaml 的工具约束（实测，不是偏好）

**★ `patch` / `write_file` 工具会被安全护栏拒绝改 `~/.hermes/config.yaml`**：
报 `Refusing to write to Hermes config file ... Edit ~/.hermes/config.yaml directly
or use 'hermes config' instead`。**改配置要走 `hermes config set`。**

**★ `hermes config set` 只能设叶子值，不能整块替换 section**：
设 `fallback_providers`（list）可以；设 `fallback_base_model_routing`（含子键的 section）报
`Cannot set 'X' to a scalar — 'X' is a configuration section with 2 sub-key(s)`，
必须用点路径：`hermes config set <section>.<subkey> <value>` 逐叶写。

**★ `hermes config set` 能写列表**：把 JSON 字符串传给 value 即可
（`hermes config set fallback_providers '[{"provider":"x","model":"y","base_url":"z"}]'`）。
写完立即 `hermes config get <key>` 回读确认。

**★ 改配置不破坏脱敏凭据**（前提是走 `config set` 而不是 `safe_load`/`safe_dump` 重写整个 yaml）。
纯注释行可以直接用 python 做文本级替换（改注释不会动任何键值），
但**改完必须 `yaml.safe_load` 验一次还能解析**，再回读关键字段。

**★ 改完配置 → `systemctl --user reload hermes-gateway.service` 生效**（见「gateway 优雅重启」）。
但注意：**改 `model.default` 不需要 reload**——gateway 每轮重读配置，新会话立即生效。

## ★ cron 不跑了时，先查「谁暂停的」，不要假设是模型漂移

**旧结论已作废**：「`hermes config set/get` 触发 runtime 模型漂移导致 unpinned cron skip」
是旧版 Hermes 的行为，**现版代码里已经没有 drift 判定机制**（搜不到 drift 检测函数），
且 `hermes config get` 实测**纯只读**（调前后 config.yaml 的 md5 一致）。
拿这条当排查起点会把你引到错误方向。

**现在的排查顺序**（按优先级）：

1. `hermes cron list` 看每个 job 的 `[paused]` / `[active]`。
2. **看 `paused_reason`**——它是直接证据：
   - **有值**（如 `"Paused by the transfer: resume it to run it here"`）→ 备份/迁移流程暂停的；
   - **为 None** → **模型熔断器**暂停的（熔断器 pause 时不写 reason）。
3. 按 reason 定位对应的脚本/组件，见上文「cron job 被自动暂停的两条路径」。
4. 恢复用 `cronjob_manage(action='resume', job_id=...)`，并**回读 `next_run_at`
   是不是未来时间**（resume 不补跑错过的轮次，`catch_up=false` 会直接跳过）。

**改配置改 cron 依然用工具而不是手改 JSON**（手改绕过状态机），但理由是
「工具会正确维护 `paused_at`/`state`/`next_run_at`」，**不是**「会触发漂移」。

## ★ Cron job 的 enabled/state 才是实况，记忆和台账都不是

`jobs.json` 里每个 job 的 `enabled` + `state` 是唯一实况。**记忆里写的「enabled=true」、
项目台账里写的「定时在跑」都可能已经失效**——用户问「那个定时任务跑了吗」时，
答案只能从 `jobs.json` 读，不能从记忆或台账读。

判定顺序：`jobs.json` 读 `enabled`/`state`/`last_run_at` → 再看 `last_status`
→ 记忆和台账只当线索。

★ **完整的 cron 维护与体检流程见 `references/cron-job-maintenance.md`**：
resume 后必须回读 `next_run_at`、区分「谁暂停的」、逐个 job 比对而非只比数量、
**job prompt 会随项目进度过期**（定稿区基线 / 脚本名 / 基线数字三类硬编码）、
agent 型与 script 型 job 的排障差异。

## ★ Hermes 升级会静默暂停 cron job，失败后不恢复

`hermes update` 期间会暂停受影响的 cron job（防止更新时它们写文件）。**升级失败、
超时或被中断时，暂停不会回滚**——job 留在 `enabled=false` / `state=paused`，
`paused_at` 记着暂停时刻。

**症状**：升级后某个定时任务悄悄不跑了；`last_run_at` 停在升级那天之前；
`next_run_at` 停在一个过去的时间点。

**定位「谁关的、什么时候关的」**：
- `paused_at` 是判据。**和升级操作的时间戳对上 = 被升级误伤**；对不上（明显更早）
  = 用户自己关的，**别擅自恢复**。
- 历史状态从 `~/.hermes/cron/jobs.json.bak_*` 备份里读（备份名带时间戳），
  逐个比对 `enabled` 就能找出「升级前 True、现在 False」的那一批；
  `~/.hermes/backups/<目录>/jobs.json` 里也有升级前快照。

**恢复用 cronjob 工具，不要手改 JSON**（手改会绕过状态机）：

```
cronjob_manage(action='resume', job_id='<job_id>')
```

恢复后回读 `enabled=true` / `state=scheduled` / `paused_at=null` 三个字段。

★ **★ resume 只恢复「调度资格」，不会补跑错过的轮次。**
恢复后 `next_run_at` 常常**仍指向一个已经过去的时间点**（例如恢复当天是
15 日，`next_run_at` 还写着 14 日 07:30），而 `catch_up=false` 意味着
**错过的周期会被直接跳过，不会自动补跑**。

→ 所以「resume 成功」不等于「这个 job 会按时跑起来」。**恢复后必须再确认
`next_run_at` 是不是未来时间**；是过去时间就手动 `cronjob_manage(action='run')`
补一轮，或把 schedule 改到下一个真实将来点。
→ 同理，用户问「那个定时任务今天跑了吗」而 job 刚被 resume，
答案要看 `last_run_at` **有没有推进**，而不是看 `enabled` 是不是 true。

★ **★ 批量恢复后要逐个 job 确认「恢复的是哪一个」**：一次升级可能同时误伤
几个 job，也可能和「用户自己关的」那几个混在一起。**用 `paused_at` 对齐升级
时刻来划分**——对齐的是误伤（恢复），明显更早的是用户主动关的（不动）。

**★ 升级验收必须逐个 job 比对 `enabled`/`state`，不能只比 job 数量**——
job 总数不变而其中几个是 paused 的情况非常常见，「数量一致」这条验收完全看不到。

## ★ 验证「重启真的生效」用 /health 的 version，别只看 PID

```bash
curl -s http://127.0.0.1:8642/health
# {"status":"ok","platform":"hermes-agent","version":"1.0.4"}
```

**version 字段直接反映进程里加载的代码版本**。in-band 优雅重启是原地 re-exec，
MainPID 可能不变——**看 version 有没有变比看 PID 和启动时间更直接**。

`hermes status` 一次给出 Gateway 状态 + 全部平台 + Jobs 数量，适合做升级后的整体验收。

## ruamel.yaml 修复经验（2026-10-15）

hermes-agent 源码 `pip install -e` 会重装包，可能使原本好的依赖重新 import 失败。

**根因**：`~/.local/lib/python3.14/site-packages/ruamel.base-1.0.0-py3.4-nspkg.pth`
这个 pth 文件在 import 时创建了空 namespace package `ruamel`，遮蔽了
site-packages 里的 `ruamel/yaml/` 子模块。

**修复**：删掉该 pth 文件即可。

**症状**：所有 Cron worker 立即报 `ModuleNotFoundError: No module named
'ruamel.yaml'`，`hermes config` 相关命令超时。

## Hermes 升级：网络限速下会卡死（2026-10 实测）

GitHub raw fetch 在限速 < 1KB/s 时：

- `git fetch origin --tags` 会**卡住数分钟无任何进展**（不报错，不退出）
- cnb 镜像（cnb.cool）单 tag `refs/tags/v0.22.2:refs/tags/v0.22.2` 也报 "RPC 失败"
- codeload tarball 下载 16MB 后**被截断**（`gztest` 报 unexpected end of file）

`v0.22.0 → v0.22.2` 实际是 **+2227 commits / 256 files**，**不是小补丁**——
限速环境下不要尝试。稳定环境：本地 `main` 分支通常领先 `cnb/main` 约 261 个 commits。

**结论要如实说**：网络条件不允许就是不允许，不要用「已升级」掩盖半拉子下载。

### ★ 当前版本实况（不要写死版本号）

**上面的限速卡死是 2026-10 的历史，现已升到 1.x。** 判断现状别再用任何写死的版本号：

```bash
cd ~/.hermes/hermes-agent && git describe --tags
git tag --sort=-creatordate | head -5
```

**规则**：涉及「Hermes 是什么版本 / 需不需要升级」时，**先 `git describe --tags` 看实况**，
再决定要不要动。写死版本号的记忆条目会过期——已经因此错报过两次
（记忆写「v0.22.0 升级不上去」而实际是 v1.0.0；后来又写「v1.0.0」而实际已到 v1.0.4）。
**本节故意不写具体版本号，改用命令自取。**

### ★ 升级完必须逐个 job 核对 cron 的 enabled/state（数量对不上号）

升级会静默暂停 cron job（见上文「Hermes 升级会静默暂停 cron job」）。
**「job 数量与升级前一致」这条验收看不到这类故障**——数量不变，功能已死。

## ★ 自主进化日报：真实数据来源与两个假阳性坑（2026-12-15）

日报由 `python3 ~/.hermes/self-improvement/agent_core.py daily` 生成，落在
`~/.hermes/self-improvement/reports/daily/daily_YYYY-MM-DD.md`。

### 事实来源（采集优先级）

| 来源 | 取什么 |
|------|--------|
| `~/.hermes/cron/output/<job_id>/<date>*.md` | 每个 cron 的每次真实运行产物（跑了几次、有没有真异常） |
| `~/.hermes/state.db` | 会话数/消息数/工具调用数/token（`sessions` 表 `started_at` 是 unix 时间戳） |
| `logs/learning_<date>.json` / `logs/improvements_<date>.json` | 学习与改进沉淀 |
| `logs/heartbeat_state_<date>.json` | 心跳采样（磁盘/内存/负载峰值） |
| `~/.hermes/state/quota_breaker.json` | 模型配额事件 |

`logs/success_*.json` / `logs/failure_*.json` **基本是空的**——没人手动往里写。
日报若只读这两个文件就会永远显示「成就 0 项 / 失败 0 项」。**必须以实测来源为主。**

### ★ 坑1：cron 产物的假阳性失败判定

cron 产物格式是 `## Prompt ... ## Response ...`。**标准 prompt 模板本身就写着
`[CRON_FAILURE]` 和 `Traceback (most recent call last)` 这两个字符串**——
全文 grep 会把每一次正常运行都判成失败（实测 170 次跑出 4 份假阳性）。

**修法**：只匹配 `^## Response\s*$` 之后的正文段；no_agent 脚本型产物没有
Response 段，整篇算正文。

### ★ 坑2：HTTP 429/402 不是 cron 崩溃

熔断器脚本（`quota_circuit_breaker.py`）的**正常输出**里就带
`HTTP 429` / `HTTP 402` / `配额耗尽`——那是它在报告上游模型配额耗尽，
属于监控结论，不是那个 cron 挂了。把它当 marker 会误报一堆失败。

**修法**：失败 marker 只留 `Traceback (most recent call last)` / `[CRON_FAILURE]` /
`RuntimeError:` / `Error:`；429/402 单独归到「配额事件」分类。

### ★ 判据要能区分「真的失败」和「只是报告了失败」

真正的失败产物长这样（正文第一行就是 `[CRON_FAILURE]`）：

```
[CRON_FAILURE]

本轮未完成，未能交付 8 章平台草稿。
...
```

2026-12-13 小说 job 失败那轮就是真失败（12 章没交付完），
日报/周报的「Cron 真实异常产物」计数=1，符合预期。

### ★ 报告里不要出现已下线组件的名字

日报模板的「系统状态」表原本硬编码了两个早已不存在的服务名，
输出里永远是 `UNKNOWN` / `DOWN`，纯噪音且会误导。
已改为探测实际在跑的组件：Hermes Gateway(8642) / NapCat(3000) / Hermes Web(18800)。
**加新的状态行时，探针必须对准真实在监听的端口**，别留占位。

## ★ 判定 config.yaml 里某个键是不是「活的」（2026-12-16 实测）

**config 校验器接受 ≠ 运行时读取。** 有两类键会安静地躺在 config.yaml 里、
被校验器放行、但**没有任何代码读它们**——照着它们写运维方案会做无用功。

**判定方法（找消费方，而不是找配置项）**：

```bash
cd ~/.hermes/hermes-agent && git grep -n "<config_key>" -- '*.py' \
  | grep -v '^hermes_cli/config.py' \
  | grep -v '^hermes_cli/setup_quick.py' \
  | grep -v '^tests/'
```

- **输出为空 = 死键**。`hermes_cli/config.py` 里的命中只说明它被登记为
  「磁盘上合法但 DEFAULT_CONFIG 故意不收录」的 root（`_EXTRA_KNOWN_ROOT_KEYS`），
  **不代表生效**；`setup_quick.py` 里的命中只是写默认值。
- 有命中 = 找到它在哪读，沿着调用链确认到真正的请求路径。

**权威验证是用运行时探针，而不是静态搜索。** 例：fallback 链用
`hermes_cli/fallback_config.py:get_fallback_chain` 读（探针脚本见
`autonomous-ai-agents/hermes-agent/references/model-fallback-chain-2026-06-10.md`）；
辅助模型读 `auxiliary.*`。

### 本机已确认的两个死键（2026-12-16 实测，Hermes v1.0.4）

| 死键 | 真相 |
|---|---|
| `smart_model_routing` | 实现 `agent/smart_model_routing.py` 已被**上游提交 `424e9f36b0` 删除**（PR #12732，2026-04-19，删 195 行 + 官方文档段），该提交是本地 HEAD 的祖先 |
| `fallback_base_model_routing` / `base_model_routing` / `use_for` | 全仓无任何源码消费方；config.yaml 里那套 13 档 tiers 声明**完全不影响运行时** |

**真正生效的模型路由面只有四处**：`model.default` / `model.provider`、
`auxiliary.<task>`（按任务副模型——这才是「便宜模型干粗活」的入口）、
顶层 `fallback_providers`（故障切换，不是分流）、`provider_routing`
（provider 级 only/ignore/order/sort）。

⚠️ **Hermes 没有 per-turn 或 per-step 的模型路由**——`model` 在 agent 构造时
解析一次。官方文档至今仍在描述 `smart_model_routing`，那是旧版本文档；
`agentwikis.com` / `website/docs/user-guide/configuration.md` 不可信，
以本地 checkout 为准。

**推论：别再写「短消息走 cheap model」这类审计结论。** 详见
`research/step-level-model-routing-2026` 技能。

## ★ `bin/sync-skills` 会用 dotfiles 覆盖 `~/.hermes/skills`（2026-12-16 踩坑）

`~/dotfiles/bin/sync-skills` 的方向是 **dotfiles → ~/.hermes/skills**，
用 `cp -a` 就地覆盖。**但 `skill_manage` 是写 `~/.hermes/skills` 的**——
于是「用 skill_manage 改完，再跑 sync-skills」会把改动**用 dotfiles 里的
旧副本覆盖掉**。

2026-12-16 实测踩中：给 `hermes-ops-playbook` 用 skill_manage 加了章节，
随后跑 `sync-skills hermes-ops-playbook`，结果 dotfiles 里 2026-12-11 的
173 行旧版覆盖掉了 2026-12-15 的 400+ 行版本，**丢了 10 个章节**
（主模型自动切换 / 杀后台进程自匹配 / config.yaml 工具约束 / cron 暂停归因 /
upgrade 静默暂停 / /health version / 升级限速 / research_queue 坑 / 分层基线 /
自主进化日报）。

**恢复办法**（没有备份也能救）：skill 的内容曾被 `skill_view` 工具返回并写进
state.db 的 messages 表，用 SQL 直接捞：

```bash
sqlite3 ~/.hermes/state.db "SELECT content FROM messages
 WHERE tool_name='skill_view' AND content LIKE '%\"name\": \"hermes-ops-playbook\"%'
 ORDER BY id DESC LIMIT 5;"
```

每条是 JSON，取 `content` 字段即技能全文；按 id 倒序多取几条，取最新的。
（`session_search` 也能定位到对应的历史会话。）

**铁律**：改完技能后，**dotfiles 和 `~/.hermes/skills` 两边都要一致**；
用 skill_manage 改的，要**把新版本反向写回 dotfiles**再提交，否则下次
sync 会把它抹掉。改完 dotfiles 侧后一律 `./bin/sync-skills <category>`。

## research_queue.json 的坑

- **路径是 `~/.hermes/self-improvement/research_queue.json`**，**不在 `~/.hermes/` 根目录**
  （2026-12-13 实测：根目录下找不到，实际在 `self-improvement/` 子目录里）

- 顶层结构：`topics`（legacy，41 条，已全部 completed）+ `new_entries`（51 条）
  → **pending 主题全在 `new_entries` 里**，去 `topics` 里找是白费功夫
- 文件含**裸控制字符** → `json.loads` 必须 `strict=False`
- 并发进程 `research_loop.py` **每约 2 小时重写该文件** → 改前先 `cp` 备份
- 用**独立 python 子进程**读写：`execute_code` 内核可能有文件缓存，
  出现「grep 命中但 json 里找不到条目」的幽灵现象
- 技能落地路径：先写 `~/dotfiles/skills/<name>/SKILL.md`，再 `cp -aL` 到
  `~/.hermes/skills/`（**必须是真实目录**，软链触发 security warning）

## 分层基线/参照臂：逻辑只能有一份

（2026-10-28 修 `skill_uplift.py` 的教训）

**禁止在两条调用路径各写一遍基线选择逻辑。** 当时的 bug：
`select_probes` 读 `SkillStats.uplift` 永远减反应基线，
`build_report` 却按证据 tier 重算 → **两路径两个数**，
导致 3 个正增益技能被误标 `negative-uplift-suspect`，**指控了有益技能**。

**修法**：`tier_matched_arm()` / `tier_matched_uplift()` 抽成单一函数共用。

**配套约束**：探针队列这类「带指控语气」的输出，必须与旁边显示的数字**逐位自洽**——
数字和结论对不上时，读者无法分辨哪个是错的。

**指控门槛**：只允许 **Tier-1 人类反应证据**指控技能有害；自报数据只能**排序**，不能指控。

<!-- rescued-from-live 20261227_231158: live 独有内容，dotfiles 缺失 -->
★ **cron job 的 prompt 里引用的脚本路径同属这条规则**：只能写 `~/.hermes/scripts/...`，
不能写 `~/.hermes/cache/scratch/...` —— scratch 24h 一清，job 跑到那一步才发现脚本没了。
改完 prompt 用这段扫一遍不存在的引用：
import os, re, sys
sys.path.insert(0, "/home/saber/.hermes/hermes-agent")
from cron.jobs import load_jobs
for j in load_jobs():
    p = j.get("prompt") or ""
    for path in sorted(set(re.findall(r"(?:~|/home/saber)[\w./\-一-鿿：_]+\.(?:py|json|md)", p))):
        if not os.path.exists(os.path.expanduser(path)):
            print(j.get("id"), "缺失:", path)
**★★ 但「只列 agent 型」还要是「agent 型全集」——漏列一个就漏一个。**
实测：熔断时只暂停了写作 job，同项目的上传 job 不在名单里 → 它照原时间点跑，撞 429
整个 turn 白费（`last_status=error`，还要人工补）。→ **改名单后拿 `jobs.json` 里
`no_agent=False` 的全集逐个对**，别凭「哪个最重」的印象挑。
**★★★ 2026-12-27 实锤第二个漏洞：保护动作不能挂在「状态切换」子分支里。**
旧逻辑把 pause 塞在 `if quota and fail_streak>=N and not in_backup:` 分支内。
一旦**已经在备模型上**（`in_backup=True`），后续每轮 quota 判定都命中「无需切换」
那条路 → **一个 job 都不会被暂停**。
实测后果：12-27 11:00~14:46 连续 **54 轮**判定「主模型配额耗尽」，
中间研究/日报/Daily Report 照原时间点跑、每轮撞 429 整轮白费。
→ **修法**：把「切模型」和「暂停重任务」拆成两个独立动作，
暂停分支的进入条件只判 `verdict == quota and fail_streak >= FAIL_STREAK`，
不再看 `in_backup`；输出文案要区分「刚切到备模型」和「已在备模型上运行」。
**★★★ 名单类配置的铁律：拿数据源全集逐个对，不要凭印象。**
2026-12-13 补 HEAVY_JOBS 时漏了 4 个（自主研究/Daily Report/日报/周报），
当时它们 `enabled=false` 所以漏列无感；**2026-12-27 实测全部 enabled=true 且在跑**，
漏列立刻显形 → 4 份研究产物 + 1 份 Daily Report + 1 份上传全部 RuntimeError 2067。
→ **任何「暂停/保护某类对象」的名单，改完必须用脚本对全集**：
import json
d = json.load(open('/home/saber/.hermes/cron/jobs.json'))
jl = d if isinstance(d, list) else d.get('jobs', d)
if isinstance(jl, dict): jl = list(jl.values())
agent = {j['id'] for j in jl if not j.get('no_agent')}
print('漏列:', agent - set(HEAVY_JOBS), '多列:', set(HEAVY_JOBS) - agent)
**★★ 熔断器改完必须过「负控 + AST + 实跑」三关**：
1. **AST 结构验证**（防「整个模块被当成 docstring」的静默损坏）：
   `python3 -c "import ast; t=ast.parse(open(SCRIPT).read()); print(len(t.body))"` —— 顶层只剩 1 个 `Expr` = 坏了。
2. **负控测试**：mock 掉 `job_paused/pause/resume/set_primary/load_state/save_state/probe_primary`，
   覆盖「已在备模型+耗尽」「主模型+耗尽」「全部已暂停」「恢复」「常态静默」「瞬时异常」6 条路径。
   ★ 踩坑：只 mock `job_paused/pause` 不够——`main()` 会从**磁盘**读 `load_state()`，
   mock 不掉它就会出现「明明切了模型但断言说没切」这类**假失败**，容易误判成代码有 bug。
   必须连 `load_state/save_state/current_primary/probe_primary` 一起 mock。
   本机脚本：`~/.hermes/scripts/quota_breaker_negative_test.py`（16 断言）。
3. **实跑一次**看真实输出：`python3 ~/.hermes/scripts/quota_circuit_breaker.py`，
   正常时 stdout 为空（常态静默），且 `~/.hermes/state/quota_breaker.json` 的
   `mode`/`last_verdict` 要与实况一致。
## ★ 验收脚本「一次报一堆失败」时，先验验收脚本自己（2026-12-16 自踩）
一轮最终验收同时挂掉 3 个条目（引号配对 10/20 章、草稿箱 20 篇、cron 全 scheduled），
**三个全是验收脚本/数据源的问题，被测对象一个没错**。
| 误报形态 | 机制 | 正确做法 |
|---|---|---|
| 对 `text[:3000]` 做引号奇偶统计 → 10 章全报错 | 硬切片把引号从中间切断 → 截断处奇偶必错 | 校验类检查对**全量**字符串做；切片/取样只适合看样本，不适用奇偶/配对这类全局断言 |
| 读 `/tmp/xxx_state.json` 得「草稿箱 15 篇」 | 快照是 **10:35 的旧数据**，当时重复草稿还没删 | 盘点状态一律**现取**；用缓存先看 `mtime`；把旧快照当「当前状态」会白查一轮 |
| 把「cron 全 scheduled」当验收项 → 3 个 job 为 paused | 配额熔断器（`quota_breaker`）**正常保护**触发的暂停 | 保护性暂停不是故障。判据：`~/.hermes/state/quota_breaker.json` 的 `paused_jobs` 是否含该 job、`mode` 是否 `backup` |
**判据**：一次验收同时挂掉 **半数以上**条目 → 九成是验收脚本或数据源的问题。
**先把那几条单独重跑一遍验证**（单项重测、重取数据、查熔断器状态）再下结论，
不要直接去改被测文件。
★ **另：job 被熔断器暂停时 `jobs.json` 里是 `enabled=False` + `state=paused`，
不要当故障去 resume**——配额恢复后熔断器会自己恢复（前提是 `job_paused()` 的 bug 已修，
见上文）。把它写进验收项时应该写成「paused 的 job 必须是熔断器那 3 个，不能有其它」。
### ★ 手动补跑 cron 一律放后台（前台会超时自杀）
`hermes cron run <job_id>` 对 agent 型 job 要跑几分钟。**前台 180s 超时被 kill → 这次 run 记录变 `unknown`**
（`Scheduler restarted after this execution's owner exited before a durable terminal state`），
副作用不明、还得重来。
→ 用 `terminal(background=true, notify=true)` 起，然后 `hermes cron runs <job_id>` 看 `running` → `completed`。
★ 判「补跑有没有真干活」看**产物**（章节文件 mtime / 平台草稿数），不是看 run 状态：
`unknown` 可能其实干了一半，`completed` 也可能因配额报错没干活。
### ★ 手动恢复配额熔断：要 sleep 过 PROBE_MIN_INTERVAL，且要连判 2 轮
`quota_circuit_breaker.py` 有 `PROBE_MIN_INTERVAL=60` 限流（`now - last_probe < 60` 直接 return 0、
**无输出、`last_probe` 不变**，看着像什么都没做），`RECOVER_STREAK=2`（连续 2 轮 ok 才切回主模型
并 resume HEAVY_JOBS）。
python3 ~/.hermes/scripts/quota_circuit_breaker.py   # 第1轮 ok → recover_streak=1
sleep 65
python3 ~/.hermes/scripts/quota_circuit_breaker.py   # 第2轮 ok → 切回主模型 + resume
cat ~/.hermes/state/quota_breaker.json               # expect: mode=primary, paused_jobs=[]
★ 判断有没有恢复看 `quota_breaker.json` 的 `last_verdict` + `mode`，别只看 stdout
（被限流时它是静默退出）。
