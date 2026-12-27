---
name: mcp-protocol-era-negotiation-2026
description: MCP 2026-07-28 无握手协议纪元 / capabilities.extensions 扩展协商 / SEP-2640 Skills 扩展 — 附本机双层审计器
trigger: MCP 版本协商/协议纪元/2026-07-28/server discover/initialize 握手/capabilities extensions/SEP-2640/MCP Skills 扩展/skills-list/skills-get/Mcp-Method 头/MCP-Protocol-Version 头/-32022/-32020/dual-era/legacy-only/MCP 客户端兼容
version: "1.0"
author: saber
tags: [mcp, protocol, versioning, extensions, skills, sep-2640, interop, audit, agent]
related_skills: [mcp-tool-poisoning-defense-2026, agent-capability-scoping-2026, agent-retrieval-barrier-2026, agent-runtime-guardrails, hermes-ops-playbook]
---

# MCP 协议纪元协商与扩展能力（2026-07-28 / SEP-2640）

## When to Use

- MCP 连接报 **`UnsupportedProtocolVersionError` / `-32022` / `-32020`**，或服务端 400 说
  「header 与 body 不一致」
- 要判断某个 MCP server 是 **legacy-only / dual-era / modern-only**
- 怀疑「服务端明明提供了能力，客户端却看不见」
- 要接入 **MCP Skills 扩展**（`io.modelcontextprotocol/skills`，SEP-2640）
- 升级/降级 MCP SDK，或审计 MCP 客户端的协议兼容性

## When NOT to Use

- 工具描述投毒 / rug pull / 工具影子 → `mcp-tool-poisoning-defense-2026`
- MCP server 安装与授权流程 → `hermes-ops-playbook`
- 通用 agent 权限最小化 → `agent-capability-scoping-2026`

---

## 一、核心命题：MCP 在 2026-07-28 取消了握手

> **旧世界的规矩**：client 发 `initialize` → server 回 `protocolVersion` → 双方协商一个版本。
> **新世界（2026-07-28）**：**没有协商握手了**。每个请求自己带版本，服务端逐个独立接受或拒绝。

新纪元叫 **modern**，旧纪元叫 **legacy**（`2025-11-25` 及更早），两者都能支持的实现叫 **dual-era**。

### modern 纪元的 wire 契约（四个都要齐，缺一个就 -32020）

```
POST /mcp
  body._meta["io.modelcontextprotocol/protocolVersion"]   = "2026-07-28"
  body._meta["io.modelcontextprotocol/clientCapabilities"] = {...}
  header MCP-Protocol-Version: 2026-07-28
  header Mcp-Method: <必须等于 body.method>
  header Mcp-Name:   <当 params 里带 uri 时必填>
```

**这三个 `_meta` key 名是最容易踩的坑**：直觉会写成
`modelcontextprotocol/protocol-version`，但规范里真实的名字是
`io.modelcontextprotocol/protocolVersion` / `io.modelcontextprotocol/clientCapabilities`。
**写错 key 的症状极具误导性**——服务端会回 `-32601 Method not found`，
看起来像「这个 server 不支持新协议」，其实只是你的 key 名错了。

> **本机实测（2026-12-25）**：第一版探针用错 key 名，deepwiki 和 context7 双双返回
> `-32601 Method not found`，差点被写成「两个 server 都是 legacy-only」的假结论。
> 把 key 名改对后，两个 server 立刻暴露 `supportedVersions: ["2026-07-28"]`。
> **教训：协议类探针的「方法找不到」要先怀疑自己的请求体，再怀疑服务端。**

### 扩展协商：capabilities.extensions（SEP-2133）

扩展不再靠 `initialize` 交换，而是声明在 `capabilities.extensions` 里，key 是扩展 id，
value 是该扩展的 settings 对象：

```json
{"capabilities": {"resources": {}, "extensions": {"io.modelcontextprotocol/skills": {"directoryRead": true}}}}
```

---

## 二、SEP-2640：Skills 扩展（`io.modelcontextprotocol/skills`）

**SEP-2640 已 Final。** server 用普通 Resources 原语暴露 Agent Skills：

| 方法 | 必需性 | 作用 |
|---|---|---|
| `skills/list` | **MUST** | 列出全部 skill（带完整 manifest） |
| `skills/get` | **MUST** | 按 URI 取单个 skill（即使不在 listing 里也必须能取） |
| `resources/read` | **MUST**（走 Resources） | 读 `SKILL.md` 和支撑文件 |
| `resources/directory/read` | 可选 | 需声明 `directoryRead: true` 才可用 |

**一个 skill 条目的形状**（`skills/list` 返回）：

```json
{"uri": "skill://context7-mcp/SKILL.md",
 "frontmatter": {"name": "context7-mcp", "description": "..."},
 "resources": [{"uri": "skill://context7-mcp/SKILL.md",
                "digest": "sha256:c4adf2...", "size": 2981}]}
```

### 完整性规则（host 必须遵守，这是安全边界不是建议）

1. 文件读取**只能**限制在 manifest 列出的 URI 内
2. 使用前**必须**校验原始字节大小 + SHA-256 digest
3. **必须**解析 `SKILL.md` frontmatter，逐字段与条目里的 `frontmatter` 比对
4. digest 只证明「与服务端 manifest 一致」，**不证明内容可信**
5. `"resources": "dynamic"`（动态生成内容）可以拒绝接收

---

## 三、本机实测结果（2026-12-25，Hermes v1.1.0 / MCP SDK 2.3.0）

### 本机 MCP server 纪元实测

| server | 纪元 | initialize | server/discover | 宣告的 extensions |
|---|---|---|---|---|
| deepwiki | **dual-era** | ✅ `2025-11-25` | ✅ `supportedVersions: ["2026-07-28"]` | `io.modelcontextprotocol/ui` |
| context7 | **dual-era** | ✅ `2025-11-25` | ✅ `supportedVersions: ["2026-07-28"]` | `io.modelcontextprotocol/skills` `{directoryRead: true}` |

**两个 server 都是 dual-era，而且都支持 modern 纪元。**

### 客户端侧实测（用 Hermes 自己的 MCP client 端到端跑）

```
deepwiki:  result_type=DiscoverResult  sdk_protocol_version=2026-07-28
            used_discover=true  used_initialize=false
            extensions_held_by_client={"io.modelcontextprotocol/ui": {}}
context7:  result_type=DiscoverResult  sdk_protocol_version=2026-07-28
            used_discover=true  used_initialize=false
            extensions_held_by_client={"io.modelcontextprotocol/skills": {"directoryRead": true}}
```

### ★ 本机真实缺口（5 条，按严重度）

| # | 缺口 | 严重度 | 证据 |
|---|---|---|---|
| **G1** | **宣告了扩展却没有客户端代码路径**：context7 宣告 Skills 扩展，Hermes 的 client 确实把它握在 `capabilities.extensions` 里，但 `tools/mcp/` 下 **`skills/list` / `skills/get` 代码路径 0 处** → 线上可取的 skill，agent 看不见 | **高** | `grep "skills/list" tools/mcp/*.py` → 0 命中 |
| **G2** | **`capabilities.extensions` 一次都没被读**：Hermes 的 MCP 源码里 `extensions` 在 **code** 里 0 命中 → 所有服务端宣告的扩展被静默丢弃 | **高** | code-only 扫描 0 命中 |
| **G3** | **-32022 / -32020 只存在于散文里**：两个现代纪元错误码在 Hermes 的 docstring 中被提到，但**没有任何代码路径**分类它们 → 服务端的版本拒绝不会被区别对待 | 中 | code-only 扫描 0 命中（散文命中会造假 PASS，见下） |
| **G4** | **每次连接重新协商纪元**：规范说 client SHOULD 缓存纪元（stdio 按进程、HTTP 按 origin），Hermes 每次 connect 都重跑 `_negotiate_session` | 低 | `era_cache` 代码 0 命中 |

### 丢失的具体价值：context7 的 skill 就在线上

按规范正确取（`skills/list` → `resources/read`）能拿到 **1 个 skill**：

```
uri:        skill://context7-mcp/SKILL.md
frontmatter: name=context7-mcp
            description=「This skill should be used when the user asks about libraries,
                          frameworks, API references, or needs code examples...」
size:       2981 bytes   digest: sha256:c4adf205fb49a5bd14e55d0d78ebb784fa528dbf312beadddb1491de7217e925
```

内容是一份完整的 Context7 使用指南（**Step 1 resolve-library-id → Step 2 选最佳匹配 →
Step 3 query-docs**，含 version 参数的传法说明）。

**Hermes 本地 1316 个 SKILL.md 里，0 个是 context7 的这个 skill。**
也就是说：context7 已经在替 Hermes 保管一份「怎么正确用 context7」的技能，
Hermes 完全不知道它存在——**agent 每次用 context7 都得靠模型自己摸出正确调用顺序**。

> 这正是 SEP-2640 存在的理由：把「怎么用我」的流程留在服务它的那一方。
> 客户端不读 extensions，这层价值就是 0。

### ★ 一个必须记住的判定陷阱：散文命中会造假 PASS

Hermes 的 `tools/mcp/errors.py` 注释里写着
`` ``32022`` `` 和 `` ``32020`` ``——但那是**给人看的说明**，不是分类逻辑。
用 `"-32022" in source` 这种朴素子串扫描会得出「已处理」的错误结论。

**审计必须区分 code 与 prose**：剥离 comment + **docstring**，保留普通字符串字面量
（协议 key 只可能以字面量形式存在）。这个区分本身有坑：

- 剥离**所有**字符串字面量 → 协议 key 全被隐藏 → 反向造假
- 只剥离 docstring + comment → 正确

**本机自测当场抓到了这个 bug**：第一版实现剥离全部字面量，自测
「envelope key detected in code」立刻 FAIL，改成只剥 docstring 后 11/11 通过。

---

## 四、审计器（本机实测脚本）

```bash
# 自检（合成正反两路对照，11 条断言）
python3 scripts/mcp_era_audit.py --self-test

# 全量审计（wire + client + code 三层）
# ★ 必须用 gateway 自己的 venv + PYTHONPATH，否则 client 层跑不起来
GWV=$(ls -d ~/.hermes/installs/*/environments/*/venv 2>/dev/null | head -1)
cd ~/.hermes/hermes-agent && PYTHONPATH=~/.hermes/hermes-agent \
  $GWV/bin/python ~/.hermes/skills/research/mcp-protocol-era-negotiation-2026/scripts/mcp_era_audit.py

# 只跑 wire 层（不依赖 gateway venv）
python3 scripts/mcp_era_audit.py --wire-only
```

退出码：`0` = 无缺口，`1` = 有缺口，`2` = 审计跑不起来。

### 三层设计（单层有 bug 就会藏住真缺口）

| 层 | 测什么 | 为什么不能省 |
|---|---|---|
| **L1 WIRE** | 直接发裸 JSON-RPC：纪元、supportedVersions、capabilities.extensions、扩展是否真能调 | 唯一的事实源。SDK 的观点可能与服务端不一致 |
| **L2 CLIENT** | 用 agent **自己的** MCP client 端到端跑：协商到的版本、client 最终握住的 extensions | 证明「拿到了但没用到」，还是「根本没拿到」 |
| **L3 CODE** | 扫 agent 自己的 MCP 源码（**code-only**） | 回归保护：改了代码立刻能测出来 |

### 自测覆盖的反例（不跑真实安装永远发现不了自己的 bug）

- legacy-only / dual-era / modern-only 三种纪元都要能正确分类
- **空输入不得崩**（返回 `unknown` 而不是抛异常）
- **docstring 里的功能名不得被当成代码**（防造假 PASS）
- **真实的字符串字面量必须可见**（防反向造假）
- 合成「现代 server 宣告了扩展但客户端没路径」→ 必须报 G1+G2
- 合成「legacy-only 安装」→ **不得**报 G1（否则是误报噪声）

---

## 五、落地建议（按性价比排序）

1. **G2 优先**（改一处，收益最大）：在 `tools/mcp/connection.py` 的 `_negotiate_session`
   拿到结果后，把 `capabilities.extensions` 记进 server task，再由 `handlers.py`
   按扩展 id 分发到对应 handler。**只读不做事** → 至少让状态可见。
2. **G1**：新增一个 `skills` 工具族（`skills/list` + `skills/get` + `resources/read`），
   并按 SEP-2640 的完整性规则做 digest/size/frontmatter 三重校验。
   ⚠️ **校验必须做**——digest 只是一致性，不是信任。
3. **G3**：在 `tools/mcp/errors.py` 的分类器里把 -32022 / -32020 各自归类，
   与「method not found」「401」「transport 不匹配」区分开。
4. **G4**：按 origin（HTTP）/ 进程（stdio）缓存纪元，避免每次连接重跑协商。
5. **协议 auto 模式**：本机 `connection.py` 已支持 `protocol: auto|legacy|stateless|modern`，
   服务端升级后可直接切 `modern` 验证。

---

## 六、方法论沉淀（本轮新踩的坑）

1. **协议探针的「方法找不到」先怀疑自己的请求体。** 三个 `_meta` key 名猜错，
   症状是 `-32601 Method not found`，和「服务端不支持新协议」一模一样。
2. **判定「代码是否实现了 X」必须 code-only 扫描。** 散文命中 = 假 PASS；
   剥光字面量 = 反向假 PASS。只剥 comment + docstring。
3. **「客户端拿到了扩展」≠「客户端用上了扩展」。** 必须分 L2（拿到了）和 L3（有没有代码路径）
   两层量。本机的 G1 正是这种「拿着金饭碗要饭」的情况。
4. **运行时真相 ≠ 依赖声明。** `pyproject.toml` 钉 `mcp==2.3.0`，但系统 user-site 里还躺着
   `mcp 1.27.0`，gateway python 又完全不带 mcp。**真正生效的是 gateway 那个 install venv**
   （`~/.hermes/installs/*/environments/*/venv`）——审计脚本必须用那个 venv 跑，
   否则测的是一个不存在的环境。
5. **读服务端错误文本是最快的协议真值来源。** 本机第一次拿到正确的 `_meta` key 名，
   就是从服务端 `-32602` 的报错里读出来的，不是从文档里猜的。

---

## 参考

- MCP Versioning and Compatibility（draft）：
  https://modelcontextprotocol.io/specification/draft/basic/versioning
- MCP Skills 扩展总览：
  https://modelcontextprotocol.io/extensions/skills/overview
- SEP-2640 Skills Extension：
  https://modelcontextprotocol.io/seps/2640-skills-extension
- ext/skills 规范仓库：https://github.com/modelcontextprotocol/ext-skills
- Python SDK Skills 扩展实现：
  https://github.com/modelcontextprotocol/python-sdk/blob/main/src/mcp/extensions/skills/server.py
- 本机审计脚本：`scripts/mcp_era_audit.py`
