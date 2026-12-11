# GitHub 网络受限环境的实战绕法

本机网络对 GitHub 有多层限制，实测有效的绕法记录。

## 1. release 资产下载被墙

`github.com/.../releases/download/...` 和 `ghproxy.net` 都超时。

**可用**：`api.github.com/repos/<owner>/<repo>/releases/assets/<id>`
配 `Accept: application/octet-stream`。配合 `releases/latest` API 里的
`digest` 字段可校验 sha256。

**uv tool install 的 wheel 文件名必须带版本**（`agent_reach-1.6.0-py3-none-any.whl`），
用 `ar.whl` 会报 `filename is invalid: Must have a version`。

## 2. 单连接限速：并发分片（9 倍提升）

`api.github.com/repos/<o>/<r>/releases/assets/<id>` 支持 Range 请求，
但**单连接被限速 25KB/s**。

并发 12 个 4MB 分片各写 `.partN` 文件，最后拼接 + 校验 release 里公布的
sha256 → 可达 **228KB/s**。

实测：216MB 的 CloakBrowser chromium 从 137 分钟降到 14 分钟。

> 这个模式对任何大资产下载都适用。

## 3. 未认证 API 配额

- `core` = 60 / 小时
- `search` = 10 / 分钟（看 `x-ratelimit-resource: search`）

反复测 search 容易耗尽，agent-reach 会当 `RATE_LIMITED` 并给渠道上
1 小时冷却。

**agent-reach 卡死的 RATE_LIMITED**：报 `RATE_LIMITED` 但 `attempts` 为空、
`elapsed_ms` 几毫秒 = **根本没调 API**，是渠道冷却短路且会自锁
（backend_health 里 gh 后端 NEED_SETUP → 暂停 → 升级为渠道冷却 →
每次尝试又写回）。

**修复必须同时清 state.json 三个键**：
`cooldowns[ch]`、`setup_failures[ch]`、**`backend_health[ch]`**
（最易忘的是 `backend_health`）。

**诊断**：elapsed_ms 个位数 = 冷却短路；attempts 非空 = 真后端错误。

## 4. 技能软链会触发 Hermes 安全警告

agent-reach 等多 AI 安装器把技能放在 `~/.agents/skills/` 并**软链**到
`~/.hermes/skills/`。Hermes 用 realpath 解析技能路径，**只信任
`~/.hermes/skills/`**，所以每次加载都记
`Skill security warning for X: skill file is outside the trusted skills directory`
（报错里的路径看着在信任目录内，是 realpath 暴露的）。

**修法**：把软链换成真实副本（`cp -aL` 解引用），并用
`~/.hermes/scripts/sync_agent_reach_skill.py` 保持同步
（agent-reach update 会改 `~/.agents` 那份）。
健康巡检已集成自动检测 + 自动修复。

## 5. Hermes 升级网络限速

GitHub raw fetch 在限速 <1KB/s 时，`git fetch origin --tags` 会卡住数分钟
无进展。

- cnb 镜像（cnb.cool）单 tag `refs/tags/v0.22.2:refs/tags/v0.22.2` 也报「RPC失败」
- codeload tarball 下载 16MB 后被截断（gztest 报 unexpected end of file）
- v0.22.0 → v0.22.2 实际 +2227 commits / 256 files，**不是小补丁**

稳定环境：本地 main 分支通常领先 cnb/main 约 261 个 commits。

## 6. Cloudflare WARP

Arch 上 `cloudflare-warp-minimal-bin` 已装。免费档出口归属地锁死 `loc=CN`：

- ✅ 能解 DNS 污染类封锁（YouTube / V2EX 已通）
- ❌ 不能用于 OpenAI 地域解锁（OpenAI 被 SNI 精确匹配拦截；
  尾点 SNI 绕过但应用层仍 403 unsupported_country_region_territory）

```bash
systemctl start warp-svc && warp-cli --accept-tos connect
```
