---
name: local-env-layout
description: 本机环境布局：venv、图形栈、GPU、浏览器、容器端口。
version: 1.0.0
author: Luna
license: MIT
metadata:
  hermes:
    tags: [environment, venv, xvfb, torch, docker]
    related_skills: [browser-use, torch-cpu-swap-no-gpu]
---

# 本机环境布局

## When to Use

- 搞不清某个 python 环境/依赖装在哪
- headed 浏览器起不来、看不到 X server
- torch 报 CUDA / libcublasLt 错
- 找 NapCat / 服务的真实监听端口

## Hermes venv 布局（2026-10-24 修正）

| 路径 | 用途 |
|---|---|
| `~/.hermes/hermes-agent/.venv` | **Hermes 自身解释器**（py3.14，含 browser_harness，gateway 实际使用） |
| `~/.hermes/hermes-agent/venv_new` | 独立 browser-use CLI 环境（py3.14，316M，`browser_automate.py` 用） |
| `~/.hermes/venv` | akshare/pandas ETF 环境（py3.13，227M） |
| `~/.venvs/kokoro` | **已删**（拉 2.5GB CUDA 依赖，无 GPU 纯浪费） |

旧的 `venv` 已不存在。`browser_automate.py` 的 `_candidates` 要含 `venv_new`。

## 图形环境（2026-10-29 实测，已修正旧结论「本机无Xvfb」）

`xvfb.service` 已装且常驻（`systemctl --user status` 可见，enabled）。

- `/tmp/.X11-unix` 下有 **X0** 和 **X99** 两个显示
- `DISPLAY=:99 chromium --version` 正常返回，headed 启动可用

> **xvfb 服务 ≠ 自动有 $DISPLAY 环境变量**——子进程要自己显式传
> `DISPLAY=:99` 或 `:0`。

抖音风控是另一层问题：普通 chromium 访问 douyin.com 仍落「验证码中间页」
（argus-csp-token），headless/headed 都过不去，需 CloakBrowser stealth 补丁
（`navigator.webdriver=False`）。Twitter/IG/LinkedIn 等登录类渠道现在有
xvfb 加持。

## 本机无 NVIDIA GPU

Intel 核显，`nvidia-smi` 不存在，`/dev/nvidia*` 无节点。

Hermes 主 venv 曾装 CUDA 版 torch 2.15.0+cu132，带 nvidia(3.0G) +
triton(996M) = **5.1G 纯浪费**。2026-12-07 已换成 `torch 2.15.0+cpu`，
venv 从 5.8G → 1.5G。

**关键坑**：
- **不能直接删 `nvidia/` 目录**——`torch/__init__.py` 会预加载 `libcublasLt`，
  删了就报 `libcublasLt.so.* not found` 直接 import 失败。必须装 +cpu wheel。
- `uv pip install --target` 布局会让 torch C 扩展加载失败
  （"It appears that PyTorch has loaded the torch/_C folder"），
  必须用 `uv pip install --python <venv>/bin/python` 直装进 venv。

脚本：`~/.hermes/scripts/swap_torch_cpu.py`（`--plan/--apply/--verify/--rollback`，
带自动回滚）。详见技能 `torch-cpu-swap-no-gpu`。

## browser-use CLI 连不上浏览器的正解

本机 chromium 被强制注入 `--user-data-dir=/tmp/...scoped_dir` + `--incognito`，
所以 `~/.config/chromium/DevToolsActivePort` **永不出现**，自动发现路径必然失败
→ 报 "chrome-not-running"。

**必须用 `BU_CDP_URL=http://127.0.0.1:<port>` 指向专用实例。**

- Hermes 自带 browser_exec 占 **9222**
- 专用实例用 **9223**
- 已建 systemd user service `hermes-browser-cdp.service` 常驻

## 容器端口

| 服务 | 端口 |
|---|---|
| NapCat OneBot HTTP | 3000 |
| NapCat OneBot WS | 3001 |
| NapCat WebUI | 6099 |
| Hermes 反向 WS（NapCat 连入） | 18800 |
| 局域网二维码服务 | 8877 |
| Hermes Gateway API | 8642 |

> NapCat 容器内 OneBot HTTP 3000 **未监听 = 未登录**（见技能
> `qq-protocol-bot`）。

## playwright 在哪个 python

`~/.local/lib/python3.14/site-packages/playwright`

可用解释器：`~/.hermes/tools/python-3.14.9*/bin/python3.14`

**其他 venv（`~/.hermes/venv`、`hermes-agent/.venv`）都没有 playwright**，
直接 `python3 script.py` 会报 `ModuleNotFoundError: No module named 'playwright'`。
