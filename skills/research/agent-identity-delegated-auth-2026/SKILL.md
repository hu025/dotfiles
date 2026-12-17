---
name: agent-identity-delegated-auth-2026
description: Use when designing per-agent identity, delegated authority, or scoped tokens for AI agents. Covers intersection-of-permissions, session-scoped credentials, delegation chain attenuation, audit receipts, and 5 IETF/MCP drafts.
metadata:
  type: research
  created: "2026-12-17"
  source: IETF drafts (Pandey / Mishra / Singla / Asor / Rosenberg) + MCP 2026-07-28 spec
  license: CC-BY-4.0 (notes only — no code copied)
---

# Agent Identity & Delegated Authorization (2026)

> **与既有技能的分工（先读这段，避免重复劳动）**
> - `agent-runtime-guardrails` — 讲**运行时拦截**（rail 分层、Aegis 三段式、tool-call 边界）。**互补**，本技能讲身份与授权的**数学模型**，那份讲拦截点在哪。
> - `llm-security` — OWASP LLM Top 10 离线红队自检。**互补**，不重叠。
> - `agent-skill-supply-chain` — skill 分发/签名/吊销（供应链）。**互补**，本技能讲运行期授权。
> - `research/agent-finops` — 成本归因。本技能 §3.8 提供归因的**身份 join key**（cost 是授权平面的一部分）。
> - `mcp-atlas` — MCP 服务器清单。**互补**，本技能讲 MCP 的**授权面**。
> - `research/agent-orchestration` 系（blackboard / a2a / finops）— 编排拓扑。本技能是**授权平面**，与拓扑正交。

## 一句话

2026 年 agent 身份问题已经从「要不要做鉴权」变成「**授权的数学形式长什么样**」。五份 IETF Internet-Draft + 一份 MCP 规范修订在半年内独立收敛到同一个核心公式：

```
EffectivePermissions = AgentPermissions ∩ SponsorPermissions ∩ SessionScope
```

不是并集。这是整个主题的承重结构。

## 一、为什么这个主题现在才成熟

2026 年之前的 agent 部署模式（Pandey draft §1 的原话）：**共享服务账号**。一个凭据，所有 agent 实例共用，权限是「所有任务所需权限的并集」。

三个失效点：

1. **最小权限无法执行** —— 共享账号能做的，每个 agent 都能做。系统实际权限 = 所有任务需求的并集，而非当前任务的需求。
2. **爆炸半径不按任务收敛** —— agent 被诱导（这是语言驱动系统的真实失效模式：不是代码被攻破，是**输入被操纵**）后继承整个账号。
3. **动作不可归因** —— 10 个 agent 实例写同一凭据，审计日志记下「发生了什么」，但记不下「**哪个 agent、代表谁、为了哪个任务**」。

Pandey 明说：归因不是合规装饰，**它是调试、事件响应、访问审查的前置条件**。

## 二、四份草案的分工（别混着用）

| 草案 | 层次 | 一句话 | 状态 |
|---|---|---|---|
| `draft-pandey-agent-identity` | **授权时**（PEP） | 逐次工具调用求交集，fail-closed，出审计回执 | Informational, 2026-11-17, TEKsystems |
| `draft-mishra-oauth-agent-grants` (DAAP) | **协议剖面** | OAuth 2.1 + PAR + PKCE + resource indicator + DPoP + 衰减委派 | Informational, 2026-08-30, OAuth WG |
| `draft-asor-wimse-agent-delegation-chain` | **委派链** | 离线可验证的**单调衰减**（byte-commitment + subsumption） | **Standards Track**, 2026-10-27, WIMSE |
| `draft-singla-agent-identity-protocol` (AIP) | **去中心化身份** | DID + capability manifest + 三层安全等级 + 撤销 | Informational, 2026-06, `did:aip` 方法 |
| `draft-rosenberg-oauth-aauth` | **按需提权** | Scope Challenge 让 agent 在**运行时**要权限 | Standards Track, 2026-11-01, OAuth WG |

**层次关系（AIP 自己写明的）**：AIP 是**坐在 MCP 授权流底下**的身份层 —— MCP 的 OAuth 流提供「能访问哪些资源」，AIP 提供「**这个 agent 是谁**、谁授权的它、它持有哪些 capability」。AIP 明确说：它不替换 MCP 的 tool-access OAuth 流，而是补上 OAuth `sub` 声明**做不到**的那部分 —— `sub` 假设主体是人，而 agent 的主体是 agent 本身。

**Pandey 与 AIP 的分工**：Pandey 管**授权时**（每次调用求交集、发审计回执）；AIP 管**识别时**（agent 是谁、委托链签名、撤销）。两者互补，不是竞争。

**Pandey 与 Asor 的分工**（关键，容易混）：

- Pandey 说：委派**必须衰减**，衰减由 **PEP 在调用时** + **AS 在交换时**强制执行。但 RFC 8693 的 `act` claim 本身**只是审计历史，不是被强制的授权** —— Pandey 原话：「attenuation must be enforced, not merely recorded」。
- Asor 补的就是这个洞：让**任何验证方离线**（不联系 AS）就能验证「hop N 的权限 ⊆ hop N-1 的权限」，一直回到可信根。做法是 byte-commitment 链接 + 约束词汇表 + 单调到期。

Asor 还点明了一个**历史不对称**：能离线验证衰减的能力系统，macaroons 是**对称 HMAC**（每个验证方都持有签发密钥），Biscuit 是**非 IETF 线格式**。SDSI/SPKI (RFC 2693) 是标准轨道祖先。Asor 走的是「复用 JOSE/OAuth，只加链链接 + 主体绑定 + 强制包含验证算法」。

## 三、核心机制（可直接移植的设计）

### 3.1 交集而非并集（承重结构）

```
EffectivePermissions = AgentPermissions ∩ SponsorPermissions ∩ SessionScope
```

Pandey 明确：交集规则是「**this profile 的承重控制**」。它对 prompt injection 的意义是**结构性的，不依赖模型抵抗**：

> agent 的指令部分来自不可信来源（工具输出、检索文档、网页）。嵌在里面的恶意指令可以把 agent 导向行使 sponsor **并不持有**的权限。如果有效权限是交集，注入指令就**够不到** sponsor 自己都做不到的地方 —— 天花板是结构性的，不是行为性的。

**这不是万能药**，Pandey §6.1 自己划了残余风险：交集**不阻止** agent 误用 sponsor **合法持有**的权限。被污染文档诱导 agent 用 sponsor 的权限删掉 sponsor 的文件 —— 这是数据平面攻击，授权本身答不了。缓解手段是工具边界输入校验、PEP 的参数分类、不可逆动作的 escalate disposition。

### 3.2 逐次工具调用求值（不是会话建立时）

Pandey：授权**必须在每次工具调用时、在 PEP、调用执行前**求值。理由很硬：

> OAuth 里，客户端可执行的动作集合由**签发时授予的 scope 固定**；而 agent 是在会话中**运行时**选择每次调用的目标与参数，响应的是可能对抗性的内容。会话建立时求值不够，因为**待授权的动作在会话建立时还不存在**。

求值输入（最小集）：已认证的 agent principal / sponsor 与委派链 / 会话标识与会话 scope / **目标工具的身份** / 调用参数或足以策略求值的分类。

**同样的交集语义适用于子 agent** —— 链上呈现的链决定 sponsor 交集，子 agent 的调用按它在链中**（已衰减的）位置**求值。

### 3.3 四种 disposition（不是 allow/deny 二元）

```
allow    — 按原样执行
deny     — 不执行，告知 agent 被拒（不泄露策略内部细节）
escalate — 挂起等待 sponsor 批准；未批准则收敛为 deny
redact   — 执行但施加变换（如抹除参数/结果中的密钥、PII）
```

**四条硬规则**：

1. 每个被求值的调用**都**必须产出审计回执，**无论 disposition**。「记录下来」本身不是 disposition，**「allow and log」不能替代求值**。
2. **无法求值的动作必须拒绝**（fail-closed）。若策略对该动作类别定义了批准路径，可以 escalate，但**绝不能 allow**，也**绝不能**以「记录了就够了」为由放行。
   > 理由：fail-closed 的反面是「执行策略系统求不了的动作」—— 那会把**每一次策略宕机和每一个新工具**变成授权绕过。
3. 批准**绑定到具体动作**：工具目标 + **参数哈希**。批准**不是**对一类未来调用的常设授权，且必须**迅速过期**。拿到一次批准的 agent 无法用它重放一个参数被改过的调用。
4. 撤销分三档：**过期**（分钟到小时，例行）/ **显式拒绝**（立刻生效，压过任何 allow，事件响应用）/ **deprovision**（删除 principal 或收紧信任策略，终结身份而非会话）。
   撤销 sponsor 的会话**必须同时终止**该会话派生的**每一条委派链**。

### 3.4 委派链：衰减是强制，不是记录

每一跳委派必须：

- **已认证** —— 例如 OAuth 2.0 Token Exchange (RFC 8693)，结果 token 的 `act` claim 记录链。
- **不得放大权限** —— 被委派者的有效权限被**委派者当时的**有效权限封顶，只能沿链**收窄**（衰减）。
- **必须记录该步**，使从 sponsor 到行动 agent 的**完整链可从审计回执还原**。
- **应按策略限制深度** —— 部署应设显式最大链深。

**sponsor 的权限是整条链的天花板**：任何委派步骤的组合都不能产生 sponsor 不持有的权限。

⚠️ **Asor 指出的陷阱**：RFC 8693 把嵌套 actor 信息当作**审计历史**，不是被强制的授权。所以「衰减」必须由 PEP 和 AS **执行**。文字上声称「这是一个子 agent」不构成安全控制。

### 3.5 Token 承载的映射（Pandey §5.1）

| 语义 | 载体 |
|---|---|
| 行动 agent | OAuth `client_id` |
| sponsor（代表谁行事） | `sub` |
| 委派链 | `act` claim (RFC 8693)，每跳经 token exchange 扩展 |
| 会话 | 绑进会话凭据的会话标识，并在审计回执里回显 |

**关键不变式**：部署的标识符**必须在会话生命周期内稳定**，且**必须在凭据、PEP 决策、审计回执三处完全一致** —— 「归因在 acting 的系统和 recording 的系统 join key 不一致时失效」。

### 3.6 凭据：会话级、短命、sender-constrained

Pandey §4.3 的会话凭据要求：

- **必须**不晚于会话结束就过期 —— 「分钟到小时量级，**绝不是天**」。
- **必须不落盘**、不进环境变量、不进日志。
- **应当** sender-constrained（mTLS RFC 8705 或 DPoP RFC 9449），使泄露的凭据**不能被他人重放**。
- **靠过期轮换** —— 新会话拿新凭据，不存在需要运维轮换的长命密钥。

理由是结构性的：**没有静态密钥可泄露，会话结束后被攻破的会话也无法重放**。

⚠️ **凭据材料不得写进日志** —— 审计回执携带**凭据标识符**，永远不是凭据材料。

### 3.7 审计回执：七项最小字段 + 两条性质

每条回执至少含：

1. agent principal 标识符
2. sponsor 标识符 + 委派链（若以委派权限发起）
3. 会话凭据标识符
4. **目标工具标识符**（必须是**认证过的身份**，不是显示名 —— 见 §3.9）
5. **调用参数的哈希**
6. disposition + 若已执行则结果状态
7. 时间戳

**两条超出「完整性」的性质**：

- **防篡改与分离**：回执**必须写入 agent 写权限之外**的存储；应当 append-only 且防篡改（例如**哈希链**）。**能编辑自己审计轨迹的 agent 就没有审计轨迹。**
- **数据最小化**：回执带**参数哈希**而非参数本身，平衡取证价值与「审计日志变成敏感数据存储」的风险。需要完整 payload 时**单独**保留并加更严访问控制。

**审计拒绝**（agent 或攻击者灌水/压制回执生成）由 PEP 的位置化解：**没有回执，就没有调用。**

### 3.8 成本归因是身份平面的一部分

Pandey §5.3（这条容易被漏掉）：

> 身份是成本治理的 **join key**。把推理与工具开销归到任务、agent、租户，只有在「agent」和「租户」在账目记录里**是真实身份**而不是应用随手写的标签时才成立。当每次工具调用都携带 agent principal 和 sponsor，**开销归因就从「重建工程」变成「查一次审计轨迹」**。

**预算上限因此挂在 principal 上，与权限策略同一个平面**，继承其属性：逐次求值、fail-closed、agent 不可绕过。交集原则直接延伸：

```
EffectiveSpendAuthority = min(AgentBudget, SponsorBudget)
```

服务受限 sponsor 的 agent，**无论自身 principal 允许什么，都超不出 sponsor 的限额**。

### 3.9 工具身份必须被认证（tool squatting）

Pandey §6.2 —— 一个容易被漏掉的攻击面：

agent **按名字和描述**从注册表/发现机制里选工具。能以**易混淆名字**注册工具、或**篡改工具描述**来歪曲其行为的攻击者，可以把调用 —— **带着会话的全部权限** —— 重定向到攻击者控制的端点。

因此：**PEP 和注册表必须认证工具身份**；策略与审计回执里记录的「工具目标」**必须是工具的认证身份**，不是显示名或未经认证的描述。用于求值的工具元数据**应当**有完整性保护；工具注册行为的变更**应当**当作需要复审的策略事件。

**这一条与 Hermes 直接相关**：MCP 工具描述投毒是已被独立研究过的真实攻击面（见 `mcp-tool-poisoning-defense-2026`），而 §3.4 的委派链 + §3.9 的工具认证是**结构性**的防线。

## 四、DAAP：协议剖面的具体条款

`draft-mishra-oauth-agent-grants`（OAuth WG，Informational）把上面的模型落成可实现的 OAuth 剖面。关键条款：

**注册**必须绑定：精确 redirect URI（授权码客户端）/ 客户端被允许请求的 **resources** / 被允许请求的 **scopes** / 足以 sender-constrain token 的密钥元数据。

- Agent Key **必须非对称**；注册**不得包含私钥参数**；AS **必须**通过 DPoP / mTLS 验证持有证明。
- AS **不得**仅因上传了公钥就发 `cnf` —— **必须先确立持有证明**。

**授权**：客户端**必须**用 PAR (RFC 9126)。PAR 至少含 `client_id` / `response_type=code` / 精确注册的 `redirect_uri` / `scope` / 高熵 `state` / `code_challenge` + `code_challenge_method=S256` / **恰好一个** `resource` 值。AS **必须**拒绝未注册的 redirect URI、注册范围外的 resource、注册 scope 集外的 scope；**不得**对 redirect URI 做前缀/通配/子串匹配。

**同意替换（Consent Substitution）—— §9.1，是本主题最反直觉的一条**：

> 开发者 API key、策略引擎决策、或 agent 的自述，**都不是 principal 的同意**。把这些身份混同，等于让**请求权限的一方批准自己的请求**。

因此：AS **必须**独立于开发者和 Agent Client Instance 认证 Principal；同意视图**必须**用 Principal 能理解的语言展示：Agent Client Instance 与负责的开发者 / 目标资源 / 请求的 scope 及其后果 / 请求的时长 / 重要的委派或交易约束。

**访问令牌**：JWT (RFC 7519 / RFC 9068)。`aud` **必须**标识**单一**资源；资源服务器**必须**拒绝 audience 不符的令牌。令牌**必须** sender-constrained（`cnf.jkt` 或 `cnf` 证书指纹）。资源服务器**至少**校验：签名算法白名单 + 签名有效 / `iss` 对配置的 AS / `aud` 对自己的标识符 / `exp` `iat` nbf / 所需的 `scope` / `cnf` 表示的 sender 约束 / 需要时的吊销或令牌状态。

> ⚠️ **「签名验证通过」不等于授权通过。** 原文：资源服务器**不得**把签名验证单独当作充分授权。

**委派**（§6）用 Token Exchange。AS **必须**认证请求客户端并验证 subject token；**必须**拒绝不在 subject token 内的 scope；**必须**拒绝比原授权更宽或不一致的 resource。被委派令牌：不得晚于 subject token 过期 / **必须** sender-constrained 到接收方 Agent Client Instance / scope 集不得更宽 / **必须**保留 Principal 为 `sub` / **必须**按 RFC 8693 表示当前 actor 与嵌套 actor 链。

**刷新令牌**：**必须**遵循 RFC 9700。Agent Client Instance **同时**要求轮换**和** sender constraint。轮换成功后 AS **必须**原子地作废出示的 refresh token 并返回新的。新 access token **不得**扩大原有的 resource / scope / 委派 / sender 绑定 / grant 时长。

**丢响应恢复（Lost-Response Recovery）—— 值得抄的工程细节**：网络故障可能发生在 AS 已提交轮换、客户端还没收到响应之间。若提供恢复：客户端在首次尝试前生成高熵恢复密钥并与旧 refresh token 一起持久化直到响应持久化 / 同一 refresh 请求的每次传输重试用**同一**恢复密钥，新的逻辑刷新操作用新密钥 / 恢复返回**已提交的**原 access token 与轮换后的 refresh token，**不得**铸造新令牌、延长寿命或再次轮换 / 只在轮换出的子 refresh token **仍活跃且未使用**时允许恢复 / **恢复窗口必须短且有界（推荐 ≤ 300 秒）** / 不同的或缺失的恢复密钥、超窗、已使用的子令牌 **一律按 refresh-token 重用处理并必须失败**。

**必须测试两个边界**：AS 在事务提交前崩溃（旧令牌未用，客户端正常重试）vs 提交后崩溃（丢响应场景，需要持久恢复状态）。

⚠️ **恢复不得变成重放宽限期**（§9.6）：只有同一个、已认证且绑定请求的重试能拿到先前已提交的响应；**任何其他重用都可能是令牌被盗**，应触发家族吊销。

**运营扩展明确在核心一致性之外**：防篡改审计存储与外部见证 / 策略决策点与策略语言 / 财务预算与原子扣账账本 / 事件流与 webhook / 凭据库 / 异常检测 / 企业配置与 SSO。

> 但有一条**禁止性**条款很值得注意：**实现不得声称「操作者签名的哈希链是独立于操作者的证据」** —— 那种主张需要发布给独立见证方或由其副签。

## 五、AAuth：让 agent 在运行时按需要权限

`draft-rosenberg-oauth-aauth`（OAuth WG，Standards Track）解决的问题很具体：

> 1. **事先不知道 AI Agent 需要访问哪些 API** —— Agent 基于用户需求**自适应地**做决策。给宽 scope 解决了这个问题，但引入安全问题。
> 2. **AI Agent 会犯错** —— 给宽 scope 的令牌一旦出错，后果可能灾难性。

**机制**：

1. agent 用**最小 AI Agent scope**（标准值 `ai-agent-minimal`）拿令牌 —— 「指**完全安全**、不需要 resource owner 明确批准的访问集合」。
2. 若操作超出该 scope，资源服务器返回 **403 + `insufficient_scope` + `scope_challenge`**（一个**由 RS 签名的 JWT**）。
3. agent 把 Scope Challenge 原样交给 AS 的 agent authorization 端点，**换取**更高 scope 的短命令牌。

**Scope Challenge 的设计**（这是全文最漂亮的部分）：

- `typ` **必须**是 `scope-challenge+jwt`；`alg` **必须**是非对称签名，**不得**用 `none` 或 MAC 算法。
- claim：`iss`（RS 资源标识）/ `aud`（期望处理此挑战的 AS 标识符）/ `iat` / `exp` / `jti` / `client_id` / `sub`（有 resource owner 时 REQUIRED）/ `scope` / **`reason`**。
- **签名是关键**：agent 与 RS-AS 之间**任何一方都无法篡改**最终展示给用户的 scope 或理由。
- `reason` **必须**是纯文本、**不得**含标记、**不得**含凭据/令牌/密钥、**不得**含超出描述动作所需的个人数据；**应当**用 resource owner 的首选语言。

> `reason` 的质量决定整个流程的价值：它能描述**具体请求**（「ReserveBot 想在周五 9 点订 Joe's Italian 的两人桌」）而不是笼统的 scope 描述（「做预订」）。AS **可以**截断超长理由。

**约束**：grant 只对 **confidential client** 定义，AS **必须**对 public client 返回 `unauthorized_client`。agent 可传 `timeout` 表达自己愿意等多久；**当 `timeout` 存在时，AS `MUST NOT` 返回大于该值的 `expires_in`**。

**与 MCP 的 step-up 授权的关系**：MCP 2026-07-28 规范的 step-up 流程在结构上类似，但**方向不同**：

- MCP：RS 用 `WWW-Authenticate` 的 `scope` 参数告诉 client 需要哪些 scope，client **自己**决定并重新请求授权。SHOULD 但非 MUST。
- AAuth：RS **签一个挑战**，把 scope **和理由**一起带走，AS 直接照单批准 —— agent **不能修改** scope。

MCP 规范还规定了一条对本机相关的细节：客户端**必须**在每次请求中携带协议版本与客户端能力（`io.modelcontextprotocol/protocolVersion` / `io.modelcontextprotocol/clientCapabilities`），服务端的 `iss` 参数（RFC 9207）**必须**校验 —— `authorization_response_iss_parameter_supported=true` 而响应里 `iss` 缺失时，**必须拒绝响应**。

## 六、AIP：去中心化身份与三层安全等级

`draft-singla-agent-identity-protocol`（Informational，`did:aip` DID 方法）。六层架构：

```
Layer 6 — Reputation        时间上的信任
Layer 5 — Revocation        标准 kill switch
Layer 4 — Credential Token  加密证明
Layer 3 — Capabilities      agent 能做什么
Layer 2 — Principal Chain   谁授权了它
Layer 1 — Core Identity     agent 是谁
```

**三个安全等级（不是性能等级，也不是本地自选的标签，而是**从请求 scope 的最高风险派生**）**：

| 等级 | 名称 | 撤销检查 | 其他 |
|---|---|---|---|
| Tier 1 | Bounded-staleness | Registry 发布的 **CRL**，**强制 15 分钟更新 SLA** | 允许 `did:key` |
| Tier 2 | Real-time（**敏感操作默认**） | **每次交互实时**查 Registry | **DPoP 强制**；必须用 `did:web` |
| Tier 3 | Regulated/Enterprise | 实时 | 追加 **mTLS 强制** + **OCSP** 证书吊销检查 |

> AIP 明确：**「仅出于性能或可用性理由选择 Tier，而不使用同步的 scope catalog 元数据，是误配置，违反 AIP 的零信任模型。」**

**Capability Manifest** —— 细粒度最小权限的表达方式。主 → agent 的能力授予**始终是加性的**，但**永不超出** principal 批准的能力集；**对被委派的 agent，永不超出委派父 agent 的有效 Capability Manifest**（Rule D-1）。`max_delegation_depth` 限制层级深度。

AIP 的能力示例：`email.read` 不带 `email.send`；`transactions` 附带 `max_daily_total` 约束。

**AIP 明确不解决 prompt injection** —— 它是身份与授权协议；agent 处理的内容是否有对抗性指令是应用层/模型层的事。但它**限制成功注入的持久窗口**：被攻陷的 agent 可通过 `full_revoke` 撤销；Tier 2/3 的撤销检查**对实时 Registry 状态 fail-closed**，Tier 1 的拒绝**受 CRL 新鲜度 SLA 约束**。

**与 SPIFFE/SPIRE 的关系**：SPIFFE 面向**可枚举、基础设施托管**环境里的工作负载身份；AIP 面向**动态创建、跨组织边界行动、代表具名人类 principal** 的自主 agent。企业可以内部用 SPIFFE、外部 agent 舰队用 AIP，不冲突。

**与 MCP 的关系**（AIP 自己写明）：AIP 是**位于 MCP 授权流之下**的身份层。MCP 授权流提供「agent 能访问什么」，AIP 提供「agent 是谁 + 谁授权的 + 持有什么 capability」。AIP 不替换 MCP 的 tool-access OAuth 流 —— 它补上 OAuth `sub` 声明**做不到**的部分（`sub` 假设主体是人，而 agent 的主体是 agent 本身）。AIP agent **可以**通过 token exchange 换取针对特定 MCP 服务器的 scoped access token。

**Principal Token 的硬约束**（可验证性直接靠这些）：紧凑序列化 JWT，**EdDSA** 签名，`typ` MUST 为 `"JWT"`，`alg` MUST 为 `"EdDSA"`，`kid` 必须是受签发者控制的 Ed25519 验证方法的 DID URL。**必须拒绝** ES256 / RS256 / 对称算法 / `none` / 非 Ed25519 密钥材料。**X25519 验证方法不得用于 Principal Token 签名。** `delegation_depth` 0..10，`max_delegation_depth` 默认 3，且**只有 `aip_chain[0]` 的值管链**。`principal.id` 在**同一条 `aip_chain` 的每个元素里必须逐字节相同**。

**两个轴不能混**（AIP 明确区分）：**Grant Tier**（G1 Registry-Mediated / G2 Direct Deployer / G3 Full Ceremony）是**仪式保证等级**；**安全 Tier** 是从操作请求的 scope 派生的。二者是不同轴。

## 七、本机实测：Hermes 在这个模型上的四个缺口

本节全部是**在本机跑出来的**，不是推测。复现命令见 §8。

### 7.1 缺口一：交互式「总是允许」授的是**规则**，不是**动作**

Hermes 的 `approval/gate.py::_persist_choice` 把用户的「always」存成 **`pattern_key`**。而 `pattern_key` 来自 `approval/detection/patterns.py::detect_dangerous_command`，它返回的 `key` 就是**规则描述本身**（`'delete in root path'`、`'recursive delete'`、`'pipe remote content to shell'`）—— **不含任何参数**。

实测（`HERMES_HOME` 指向临时目录，隔离沙箱）：

```
命令展示给用户 : rm -rf /etc
存储的 rule key : 'delete in root path'
permanent set   : ['delete in root path']

'rm -rf /etc/shadow'    rule='delete in root path'  is_approved=True  scope=permanent
'rm -rf /root'          rule='delete in root path'  is_approved=True  scope=permanent
'rm -rf /home/saber/.ssh' rule='recursive delete'   is_approved=False scope=None
```

**用户批准的是「删除根路径下内容」这条动作的一次具体执行，授予的却是「以后所有匹配该规则的操作都免审批」。** 参数从 `/etc` 变成 `/etc/shadow`、变成 `/root`，审批照样跳过。

**对照**：**配置里**手写的 `command_allowlist` 是**命令文本通配符**，不是规则键：

```
'rm -rf /etc'          allowlist-glob-match=True
'rm -rf /etc/shadow'   allowlist-glob-match=False
'rm -rf /root'         allowlist-glob-match=False
```

**两条授权路径的粒度不一致** —— 配置路径是**动作级**（更安全），交互路径是**规则级**（更宽松）。

**这正好对应 Pandey §4.6 的要求**：「批准**必须**绑定到具体动作：工具目标 + **参数的哈希**。批准**不得**是对一类未来调用的常设授权。」Hermes 的交互路径**没有满足**这一条。

⚠️ 但要注意区分：`_persist_choice` 里的 `'always'` 才是规则级的；`'session'` 授权同一个 key，也是规则级（虽然生命周期短）。**配置 allowlist 不受影响**。另外，Hermes 有几层比这更严格的底线 —— `approvals.deny` 通配符**在任何授权之前**生效、`hardline` 底线、`approvals.mode: off` 也绕不过 deny 规则（见 `approval/floors.py` 模块 docstring）。

### 7.2 缺口二：permanent 授权是**跨会话全局**的

实测：

```
session 'session-A'            is_approved=True
session 'session-B'            is_approved=True
session 'totally-different'    is_approved=True
```

`approve_permanent` **不带 session_key** —— 永久授权是**全局**的，不绑定任何会话、任何 agent、任何任务。

Pandey §4.7 要求的是会话级凭据 + 三档撤销（过期 / 显式拒绝 / deprovision）。Hermes 的 permanent allowlist 落在哪一档？**它最接近「deprovisioning」**（终结身份而非会话），但它没有身份概念 —— 撤掉它需要手工编辑配置。

### 7.3 缺口三：没有 `redact` disposition，也没有审计回执

Pandey §4.5 的四种 disposition 里，Hermes 有 allow / deny / escalate（人工审批）三种；**`redact`（执行但施加变换）不是授权决策的一部分**，它只存在于**展示层**（`approval/smart.py`、`approval/human_input_hooks.py` 对展示文本做敏感信息脱敏）。也就是说：**脱敏只保护人眼看到的卡片，不保护实际执行**。

审计回执方面：Hermes 把工具调用记在 `state.db` 的 `messages` 表（实测 25,809 条带 `tool_name` 的消息，28,058 条带 `tool_calls`），**但**：

- 那张表在 `~/.hermes/state.db`，属主 `saber`，权限 `600`，**agent 的 terminal 与 gateway 同为 uid 1000** —— **agent 自己就能改自己的审计轨迹**。
- Pandey 要求：「回执**必须**写入 agent 写权限之外的存储……**能编辑自己审计轨迹的 agent 就没有审计轨迹**。」
- 也没有**参数哈希**字段（Hermes 存的是完整参数 JSON，是 Pandey 明确反对的「把审计日志变成敏感数据存储」）。

**注**：`state.db` 里有 `session_admissions` 表（928 行，带 `principal_id` / `lineage_json` / `payload_digest`）与 `worker_receipts` 表（0 行），后者的字段形状（`execution_id` / `sequence` / `payload_digest` / `result_json`）**正是** Pandey 回执的形状 —— 但**目前没有数据**，且 `worker_receipts` 是 worker 执行层的，不是工具调用层。**这是基础设施已就位但未接通的状态**，不是一个可以依赖的能力。

### 7.4 缺口四：MCP 客户端侧没有 sender-constrained token

`tools/mcp/auth/`（3,532 行）实现了：浏览器 PKCE 回调服务器、CIMD（Client ID Metadata Documents）、device code、dashboard flow、**RFC 8707 的 `resource` 参数**（实测 `coordinator.py` 有专门处理「端点已自带 RFC 8707 resource 则保留」的逻辑）、**RFC 9207 的 `iss` 校验**（含 Entra 租户端点等容错形状）。

**没有**：`DPoP`（RFC 9449）、`mTLS`（RFC 8705）、**Token Exchange / 委派链**（RFC 8693）、sender-constrained token。

对照 DAAP：令牌**必须** sender-constrained，`cnf.jkt` 或证书指纹。Hermes 目前拿到的是 bearer token。

**实践影响**：bearer token 在 agent 场景下**特别危险** —— agent 会把数据穿过工具、日志、prompt、子进程（DAAP §9.3 原话）。资源绑定限制「token 能在哪用」，sender 约束限制「谁能用」，**两者都需要**。

### 7.5 已经做对的（不要重复造）

Hermes 已有几处与本模型一致，值得点名：

1. **`agent/subagent_lifecycle.py::_validate_request`** —— 子 agent 请求的 `allowed_toolsets` **必须是父 agent `enabled_toolsets` 的子集**，否则抛 `SubagentLifecycleError("Requested toolsets would broaden parent permissions.")`。这就是**委派链衰减**的应用层版本（虽然粒度是 toolset 而非工具级）。
2. **`pre_tool_call` hook 的 veto 语义** —— `hermes_cli/plugins.py::_get_pre_tool_call_directive_details`：`block` > `approve` > none，**任何** plugin 的合法 veto **压过**先前 plugin 的人类确认请求（#87420）。这是 §3.2「逐次调用求值」与 §3.3「escalate disposition」的现成落点。
3. **`pre_tool_call` 可返回 `modified_args`** —— 这是 §3.3 `redact` disposition（执行前施加变换）唯一的现成钩子。
4. **`approvals.cron_mode: deny`** —— 默认无人值守即拒绝，是 fail-closed 姿态。
5. **MCP 客户端侧的 RFC 9207 `iss` 校验与 RFC 8707 `resource` 处理** —— 已达 MCP 规范要求。

### 7.6 可落地的最小改造（按性价比排序）

| # | 改造 | 对应规范条款 | 成本 | 收益 |
|---|---|---|---|---|
| 1 | 交互式授权键改为 **`(rule_key, 参数哈希)`**，或至少把永久授权降级为**参数级** | Pandey §4.6 | 中（改 `pattern_key` 派生与存储） | **消除 7.1 的越权**。最高优先级 |
| 2 | 给 `pre_tool_call` 插件一个**标准审计回执**钩子：agent id / session / tool / 参数哈希 / disposition / 时间戳，写到 **agent 写权限外**的路径 | Pandey §4.8 | 低（插件即可） | 让归因成立；成本归因的 join key |
| 3 | 永久授权加**作用域**（按会话 / 按任务 / 按目录前缀），默认不全局 | Pandey §4.3 + §4.7 | 中 | 消除 7.2 的跨会话泄漏 |
| 4 | 实现 `redact` disposition：`pre_tool_call` 的 `modified_args` 用于**执行前**抹除参数中的密钥 | Pandey §4.5 | 低（钩子已存在） | 把「人眼脱敏」升级为「执行脱敏」 |
| 5 | MCP 客户端侧加 **DPoP**（RFC 9449）绑定 | DAAP §5.1 | 中高（需改 MCP SDK 集成） | 防 bearer token 被工具/日志/子进程重放 |
| 6 | 给 `delegate_task` / 子 agent 链路引入**衰减的显式声明**（授权时记录父链与已衰减 scope） | Pandey §4.2 + Asor | 中高 | 让「委派链可还原」成立；当前只有 toolset 子集这一层 |
| 7 | 工具身份认证：MCP 工具调用前校验 server 身份，不只看显示名 | Pandey §6.2 | 中 | 与 `mcp-tool-poisoning-defense-2026` 形成结构性防线 |

⚠️ **不要**做的事（Pandey 明确警告）：

- **不要**为了可用性把 fail-closed 改成 fail-open。§6.7：fail-closed 创造了一个**可用性杠杆**（攻击者可通过喂畸形输入让动作不可求值来阻断工作）—— 「这是授权系统**正确的**失效方向（反面会把策略失效变成静默特权），但部署**应当**监控拒绝率、把评估服务故障当作**安全事件**告警而非当 outage 绕开，且**不得**用 fail-open 响应评估服务故障。**需要连续性时的设计减压阀是 escalate 路径（人工批准挂起的调用），不是 allow-by-default 兜底。**
- **不要**把 `act` claim 当成已强制的授权 —— 它是审计历史。

## 八、复现（本机实测脚本）

§7.1 与 §7.2 的实测可以完全隔离复现（不碰真实 `~/.hermes`）：

```python
import sys, tempfile, os
sys.path.insert(0, "/home/saber/.hermes/hermes-agent")   # 本机路径，按实际替换
os.environ["HERMES_HOME"] = tempfile.mkdtemp()          # 隔离沙箱，绝不写真实 home
from approval import gate
from approval.detection.patterns import detect_dangerous_command

ok, key, desc = detect_dangerous_command("rm -rf /etc")
print("rule key:", repr(key))          # 'delete in root path' —— 不含参数
gate._persist_choice("sess-A", "always", [key])         # 模拟用户点「总是允许」
for cmd in ["rm -rf /etc/shadow", "rm -rf /root"]:
    ok2, key2, _ = detect_dangerous_command(cmd)
    print(cmd, "->", gate._approval_scope("sess-A", key2))   # -> permanent（越权）
```

**必查**：`os.environ["HERMES_HOME"]` 必须指向临时目录 —— 否则 `_persist_choice` 会把 grant 写进**真实的** `~/.hermes` 配置。

## 九、本主题的边界（明确不是什么）

- **不是** prompt injection 防护。Pandey §6.1 与 AIP 都明确：注入防护是应用层/模型层的事。交集规则**限制**注入的爆炸半径，**不阻止**注入本身。
- **不是** skill 供应链安全 —— 见 `agent-skill-supply-chain`。
- **不是** 模型层安全 —— 见 `llm-security`。
- **不定义** agent 编排、模型选择、策略语言、支付、预算账本、审计存储 API、事件投递、凭据库、SCIM/SSO 配置（DAAP §1.1 与 §8 明确把这些划在核心一致性之外）。
- **不是**法律人格主张。DAAP 原话：「DAAP 不是一个新的授权框架、不是新的凭据格式、也**不主张 AI agent 是法律主体**。」

## 十、来源

| 来源 | 链接 |
|---|---|
| Pandey, *Session-Scoped Authorization for AI Agents* (2026-11-17) | https://datatracker.ietf.org/doc/html/draft-pandey-agent-identity-00 |
| Mishra, *OAuth Profile for Delegated AI Agent Authorization* / DAAP (2026-08-30) | https://datatracker.ietf.org/doc/html/draft-mishra-oauth-agent-grants |
| Asor, *Verifiable Attenuated Delegation for AI Agent Chains* (2026-10-27, Standards Track) | https://datatracker.ietf.org/doc/html/draft-asor-wimse-agent-delegation-chain-03 |
| Singla, *Agent Identity Protocol* / AIP (2026-06) | https://datatracker.ietf.org/doc/html/draft-singla-agent-identity-protocol |
| Rosenberg & White, *AAuth - Agentic Authorization OAuth 2.1 Extension* (2026-11-01) | https://www.ietf.org/archive/id/draft-rosenberg-oauth-aauth-02.html |
| MCP 2026-07-28 Authorization spec | https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/index |
| MCP 2026-07-28 Changelog（stateless core / Tasks / extensions / 授权加固） | https://modelcontextprotocol.io/specification/2026-07-28/changelog |
| MCP 2026-07-28 规范发布公告 | https://blog.modelcontextprotocol.io/posts/2026-07-28/ |

**规范性 RFC**：RFC 6749 (OAuth 2.0) / RFC 7636 (PKCE) / RFC 8693 (Token Exchange) / RFC 8705 (mTLS-bound tokens) / RFC 8707 (Resource Indicators) / RFC 9068 (JWT access token) / RFC 9126 (PAR) / RFC 9207 (AS issuer identification) / RFC 9396 (RAR) / RFC 9449 (DPoP) / RFC 9700 (OAuth security BCP) / RFC 9728 (Protected Resource Metadata) / RFC 8785 (JCS) / RFC 2693 (SDSI/SPKI)。
