# 供应商凭据实况与调用排错

## 凭据状态（2026-12-06 自检实测）

| 供应商 | 状态 | 现象 |
|---|---|---|
| minimax | ✅ 唯一可用 | — |
| xiaomi | ❌ 401 Invalid API Key | v1 和 anthropic 两端点都试过 |
| deepseek | ❌ 402 Insufficient Balance | 余额不足 |
| minimax-cn (ospreyai 中转) | ❌ 401 Invalid token | — |
| nvidia | ❌ 凭据条目是空壳 | env 里无对应变量 |

`fallback_providers` 已删掉 xiaomi / deepseek 两档，只留
minimax M3 (anthropic 端点) + M2.7 (v1 端点) 做同供应商降级——
**两个端点是不同后端**，一端挂了另一端仍可服务。
要恢复独立备援需充值或换 key。

## MiniMax 全量能力（2026-10-24 实测）

| 能力 | 端点 | 结果 |
|---|---|---|
| 对话 | `api.minimax.chat/v1/text/chatcompletion_v2` + `minimax-m3` | ✅ |
| 图片 | `api.minimax.chat/v1/image_generation` + `image-01` | ✅ |
| TTS | `api.minimax.chat/v1/t2a_v2` | ✅ 实测 200，64KB hex 音频，`speech-02-hd` + `female-shaonv` |
| 视频 | — | ❌ 超出用量上限（需付费） |
| ASR | — | 未探索 |

> 此前「chat 域无 TTS、须走 api.minimax.io」的结论**是错的**。

`api.minimax.chat` 与 `api.minimax.io` 是**两套独立 key 体系**，混用会 401。

## 两个必踩的坑

1. **provider 前缀**：config 里写 `minimax/MiniMax-M2.7` 这类带前缀的，
   调 API 前需剥掉 `minimax/` 前缀。
2. **OpenAI 风格端点伪装**：`/chat/completions` 即使 key 有效也返回
   401 authorized_error——**极易误判为 key 损坏**。

## 配额耗尽的两种表现

- `anthropic/v1/messages` → HTTP **429**，body 含 2056
- `text/chatcompletion_v2` → HTTP **200 但 `choices:null` + `usage.total_tokens:0`**，
  `base_resp.status_code:2056` 在 body 末尾

> 只看 HTTP 码、或只读 body 前 200 字符，都会误判成「正常」。

**修法**：读完整 body + 检查 `choices` / `total_tokens`，或改用 anthropic 端点。

配额耗尽期间 agent 型 cron 会反复撞墙烧掉整个 turn，必须**熔断暂停**，
恢复后自动 resume。

## 图片生成

```bash
POST https://api.minimax.chat/v1/image_generation
model=image-01
body: prompt / aspect_ratio / response_format=url / n / prompt_optimizer
返回 data.image_urls[0]
```

**坑**：terminal 工具输出会把 API key 凭据自动脱敏成 `***`。所以要在**同一个
shell 命令**里从环境变量取 key 放进请求头，不能先读出来再看。

套餐有额度上限，报 `2056`「已达到 Token Plan 用量上限」，过几小时自动刷新。

## TTS 音色（已定稿）

默认音色描述词：

> 自然的年轻女性说话声，日常聊天的语气，语速中等偏快，声音平实不做作，
> 像普通人打电话。

**关键教训**：提示词写情绪词（笑意/傲娇/元气）会招出明显机器味
（用户反馈「AI感太重」）。只写音质 + 「像打电话」的场景设定才自然；
文本本身要口语化带停顿语气词，别写播音稿。

封装脚本：`~/.hermes/scripts/mimo_tts.py`（MiMo voicedesign，读 XIAOMI_API_KEY，
自动剥 base_url 尾部 `/v1`）。

## MiMo TTS（绕开 MiniMax 配额墙，2026-10-29 实测）

端点 = `POST {xiaomi base_url}/v1/chat/completions`
（**不是** `/v1/audio/speech`，那个 404）。

模型：
- `mimo-v2.5-tts` — 预置音色
- `mimo-v2.5-tts-voicedesign` — user 消息写音色描述，适合软软/嗲嗲类
- `mimo-v2.5-tts-voiceclone` — 传 base64 样本

body = `{model, messages:[{user, 音色描述}, {assistant, 要念的文本}], audio:{format:mp3}}`
**文本必须放 assistant 消息**；返回 `choices[0].message.audio.data` 为 base64。

官方称限时免费。坑：base_url 已含 `https://`，别再拼，否则报
`Could not resolve host` → HTTP 000。

`/v1/models` 可列模型（含 `mimo-v2.5-asr` 转写 QQ 语音）。

edge_tts 在 hermes venv 内可用（7.3.1）。
