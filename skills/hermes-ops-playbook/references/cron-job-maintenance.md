# 定时任务（cron job）维护与体检

长篇项目、平台同步、监控类任务都靠 cron 驱动。这份文件写的是**怎么维护和体检 cron**，
不写具体某个项目的章节数。

## 一、唯一实况来源

`~/.hermes/cron/jobs.json` 里每个 job 的 `enabled` + `state` + `last_run_at` + `last_status` + `last_error`
是唯一实况。**记忆、台账、README 里的「定时在跑」都可能是过期的。**

判断一个 job「跑没跑」的顺序：

1. `enabled` / `state`（scheduled / paused）
2. `last_run_at`（有没有推进）
3. `last_status`（ok / error）
4. `last_error` 全文

★ **`last_run_at` 没推进 ≠ 没跑过**：`catch_up=false` 时错过的周期直接跳过，
job 仍会正常进入下一轮，但 `last_run_at` 会显示上一次真实运行的时间。

★ **`last_status=ok` 不等于投递成功**：还要看 `last_delivery_error` /
`last_delivery_queued` / `last_delivery_unverified` **三者都为 None**。

## 二、恢复 job 后必须回读 next_run_at

`resume` 只恢复**调度资格**，不补跑错过的轮次。恢复后 `next_run_at` 常常**仍指向一个已过去的时间点**，
而 `catch_up=false` 意味着那一次会被直接跳过。

→ **恢复后必须确认 `next_run_at` 是不是未来时间**；是过去时间就手动 `run` 补一轮，
或把 schedule 改到下一个真实将来点。

→ 同理，用户问「那个任务今天跑了吗」而 job 刚被 resume，
答案要看 `last_run_at` **有没有推进**，不是看 `enabled` 是不是 true。

→ **批量恢复后要逐个 job 确认恢复的是哪一个**——一次故障可能同时误伤几个 job，
也可能和「用户自己关的」那几个混在一起。

## 三、区分「谁暂停的」

`paused_reason` 是直接证据：

| paused_reason | 暂停来源 |
|---|---|
| 有值（如 `"Paused by the transfer: resume it to run it here"`） | 备份 / 迁移流程 |
| 为 None | **模型熔断器**（熔断器 pause 时不写 reason） |

★ 用户主动关的 job `paused_at` 会明显早于故障时间窗——**别擅自恢复用户自己关的东西**。

## 四、审计「全部 job 正常」要逐个比对，不能只比数量

**job 总数不变而其中几个是 paused 的情况非常常见，「数量一致」这条验收完全看不到。**

验收清单：

```bash
# 逐个列出状态
python3 - <<'PY'
import json, pathlib
d = json.loads(pathlib.Path("/home/saber/.hermes/cron/jobs.json").read_text())
jl = d["jobs"] if isinstance(d, dict) and "jobs" in d else d
for j in jl:
    if isinstance(j, dict):
        print(j.get("state"), j.get("id"), j.get("name"),
              "next=", j.get("next_run_at"), "last=", j.get("last_run_at"))
PY
```

★ **改 cron job 的 prompt / schedule 也要走 `cronjob_manage` 工具，不要手改 jobs.json**——
手改绕过状态机，`paused_at` / `state` / `next_run_at` 不会正确维护。
（理由是「工具会维护状态字段」，**不是**「会触发模型漂移」——见 hermes-ops-playbook。）

## 五、job prompt 会随项目进度过期

项目推进后，prompt 里写死的「定稿区：第 1-8 章」「基线：草稿箱 8 篇」「从第 9 章开始写」
全部变成错的，而 **prompt 本身不会提醒你它过期了**。

★ **每次项目推进后要复查 prompt 里的这三类硬编码**：

1. **进度基线**——「定稿区：第 N 章」「新章从第 N+1 章开始」
   → 错值的后果：agent 以为后续章节没定稿而重写，或写错章号。
2. **脚本名与参数**——上传/核验脚本改版后，prompt 里还指向旧脚本
   → 错值的后果：每轮跑一个坏脚本，cron 反复报 error。
   ★ 旧脚本的「bug 修复说明」也要写进 prompt，否则 agent 会重复用已知坏的那个。
3. **基线数字**——「草稿箱 N 篇」「已发布 0 篇」
   → 错值的后果：agent 用旧基线判断上传是否成功，把「多了 9 篇」当成异常。

★ **改 prompt 用 `cronjob_manage(action='update')`**，改完回读确认 `enabled` / `state` / `next_run_at` 没被改坏。

★ **prompt 里应该写「怎么算」而不是「算出来是多少」**——例如写「基线以第6步第0小步
`fq_check_chapters.py` 的实测输出为准」，而不是写死「基线 = 12 篇」。
前者永不过期，后者每次推进都要改。

## 六、agent 型 job 与 script 型 job 要分清

- `no_agent=False`（agent 型）：prompt 由 LLM 执行，烧配额，可能被熔断器暂停
- `no_agent=True`（script 型）：跑固定脚本，不烧配额

★ **排障时先看是不是这两类混在一起了**——「有的 job 停了有的没停」通常是
两者走了不同的调度/熔断路径，不是随机故障。

★ **熔断器只暂停 agent 型 job**（`HEAVY_JOBS` = 所有 `no_agent=False` 的任务）。

## 七、常用命令

```bash
hermes cron list                       # 列出所有 job（含状态）
# 每个 job 的历史输出都在 ~/.hermes/cron/output/<job_id>/，
# 熔断器每次运行都留档，能直接看到「已暂停 N 个重任务 cron」这类关键日志
ls -lt ~/.hermes/cron/output/<job_id>/ | head
```
