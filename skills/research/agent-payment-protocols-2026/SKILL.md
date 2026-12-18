---
name: agent-payment-protocols-2026
version: 1.0
description: Use when an agent must pay for something itself, or when designing spend caps, payment authorization, or paid MCP/API tools. Covers the four-layer agent payment stack (AP2 / ACP / x402 / MPP), x402 v2 spec mechanics (schemes, flows, facilitator), MPP as the IETF-track rival, and the AP2 v0.2 threat model — the key finding being that a valid signature does not imply user intent.
metadata:
  type: research
  created: "2026-12-18"
  source: x402 v2 spec + AP2 v0.2 threat model (arXiv:2608.23858) + MPP/x402 comparison + x402 Foundation
  license: CC-BY-4.0 (notes only — no code copied)
---

# Agent Payment Protocols (2026)

> **与既有技能的分工（先读这段，避免重复劳动）**
> - `research/agent-finops` — 讲**LLM token 成本**的归因与预算封顶。本技能讲**agent 掏真钱买外部服务**。两者都做预算，但一个是 token 账单，一个是法币/稳定币结算。
> - `research/agent-identity-delegated-auth-2026` — 讲**授权的数学形式**（`AgentPermissions ∩ SponsorPermissions ∩ SessionScope`）。本技能是那个公式在**支付面**上的具体实例：AP2 就是把「谁授权了、花多少」编码成可验证凭证。
> - `research/mcp-tool-poisoning-defense-2026` — 讲 **MCP 工具描述投毒**。本技能的 §5 证明那类攻击**会穿透到支付层**：投毒不是只污染回答，是让 agent 签出一份用户没授权的 mandate。
> - `agent-runtime-guardrails` — 讲**运行时拦截点**。本技能 §6 给出「拦截点必须落在签名之前」这一条被安全研究反复验证的硬约束。
> - `agent-protocol-stack` — 6 层协议栈总览。**它 2025 年写的 Layer 5 仍写「支付层：萌芽期，尚未收敛」，现已过时**——本技能是它的 Layer 5 补全。
> - `llm-security` — OWASP LLM Top 10 离线红队。本技能提供支付面专用的威胁目录与 AIVSS 打分口径。

## 一句话

2026 年 agent 支付**已经收敛成四层**，不是「还在萌芽」：

```
┌────────────────────────────────────────────────────────┐
│ AP2 (Google→FIDO)   授权层   「这个 agent 有权花这笔钱吗」 │
├────────────────────────────────────────────────────────┤
│ ACP (OpenAI+Stripe) 结算/购物层「agent 怎么走完结账流程」 │
├────────────────────────────────────────────────────────┤
│ x402 (Coinbase→LF) / MPP (Stripe+Tempo)  清算层         │
│                        「钱到底怎么动」                  │
└────────────────────────────────────────────────────────┘
```

**四者不竞争，是分层的**，一个真实 agent 流程会同时用到多层：
用户签 AP2 Intent Mandate 授权上限 $50/天 → agent 走 ACP 结账或 x402 按调用付费 →
AP2 mandate 随交易携带，供服务商验权。

★ **关键澄清**：这四个协议**都不决定 agent 最多能花多少**。上限在**钱包层**（key custody + spend policy）。
协议只负责「把授权和结算表达清楚」。**限额的执行点永远在模型之外**——这与 Hermes 现有的
配额熔断器是同一个架构判断（见 §7）。

## 二、x402 v2 协议机制（唯一真正需要背下来的部分）

x402 激活了 HTTP 规范里 1997 年就存在但从未被实现的 **402 Payment Required**。

### 2.1 三段握手（9 步）

1. 客户端不带支付请求资源 → 2. 服务端回 **402** + 价格/收款地址/可接受的 scheme →
3. 客户端签名并**重试同一请求**（带签名）→ 4. 服务端请 **facilitator** 验签 →
5. facilitator 返回验证结果 → 6. 服务端**执行工作** → 7. 请 facilitator 链上结算 →
8. 返回结算结果 → 9. 服务端返回资源 + 结算回执。

**facilitator 不碰钱**，它只验签和执行指令。x402.org 提供免费公共 facilitator（仅开发/测试网），
Coinbase CDP 提供带合规筛查的生产 facilitator。

### 2.2 三个 HTTP header（v2 固定不变）

| Header | 方向 | 载荷 |
|---|---|---|
| `PAYMENT-REQUIRED` | 服务端→客户端 | 价格、收款地址、网络、可用 scheme（base64） |
| `PAYMENT-SIGNATURE` | 客户端→服务端 | 已签名的支付载荷（base64） |
| `PAYMENT-RESPONSE` | 服务端→客户端 | 结算结果回执（base64） |

**变的是 `PAYMENT-REQUIRED` 里 JSON 的 `scheme` 字段**——它告诉客户端这次调用用哪种计费模型。

MCP 传输下同 9 步走 JSON：`isError: true` + `PaymentRequired` 载荷 → 重试时把签名放
`_meta["x402/payment"]` → 结算信息放 `_meta["x402/payment-response"]`。

### 2.3 五个 payment scheme（v2 完整集合）

| Scheme | 语义 | 备注 |
|---|---|---|
| `exact` | 按广告价结算这一个请求 | 最常用；客户端签固定金额 |
| `upto` | 授权上限，事后按实际用量结算 | LLM 按 token 计费场景；**客户端只签一次**，settle 时填真实数字 |
| `batch-settlement` | 一次充值 + 离链凭证 + 批量赎回 | 亚分级高频；每次付 gas 比调用本身贵时用 |
| `auth-capture` | 授权→扣款→撤销→退款 | **v2 才有**，把信用卡「授权后扣款」模型搬进 x402 |
| `exact_gasfree` | TRON 上免 TRX gas 的精确支付 | TRON 专有 |

★ `auth-capture` 值得单独记：它让**退款和拒付在 x402 内部可表达**。在此之前 `exact` 一次性移走固定金额，
**没有任何退路**。这是 x402 v2 相对 MPP 的实质补强，不是「MPP 才有」。

### 2.4 三种 payment flow（决定谁先动钱）

| Flow | 顺序 | 语义 |
|---|---|---|
| `authorization`（默认） | verify → resource → settle | 先只读验签，**资源跑成功后才动钱** |
| `upfront` | settle → resource | **先付后拿**，服务端先拿到终局性 |
| `escrow` | settle → resource → settle | 先存上限，跑完再记最终扣额 |

**`upfront` 和 `escrow` 是先收款后交付**——规格里**没有退款/拒付机制**（`auth-capture` 才补上）。
选 flow 就是选「服务端先收钱」还是「先干完活」。默认 `authorization` 是对买方更安全的那个。

### 2.5 发现机制

- **Discovery API**：`GET /discovery/resources`（可按 scheme 过滤），规范已重写（ISO 8601 `lastUpdated`、新过滤器）
- **DNS + well-known**（IETF Internet-Draft `draft-hawkins-x402-dns-discovery-02`，2026-08-22）：
  域在 `https://<host>/.well-known/x402` 发布 JSON 能力清单，DNS TXT 记录 `_x402.<domain>` 指向它。
  **消费者一次 DNS 查询 + 一次 HTTPS GET 即可确认某域支持 x402**——不需要中央目录。

★ 「不需要中央目录」这点很关键：agent 可以**自主发现**哪些服务要钱。

### 2.6 治理与规模

- **2025-05** Coinbase 发布 x402（Apache 2.0）
- **2026-04-02** Linux Foundation 宣布成立 **x402 Foundation**，Coinbase 完成协议贡献
- **2026-07-14** Foundation 正式运转，40 家成员加入；Premier 成员含 AWS、Google、Stripe、Visa、
  Mastercard、Amex、Circle、Cloudflare、Shopify、Adyen、Fiserv、Google、Solana/Stellar Foundation 等
- **2026-10-01** Linux Foundation 任命 Michael Hursta 为 x402 Foundation 执行总监

⚠️ **交易量数字互相冲突，别引单个数字**：Openfort（2026-10-01 更新）称「1.4 亿+ 笔、$6 亿+ 支付量」；
Roundhouse 公开记录（2026-12-14）称「2.51 亿笔、$5450 万、159 万钱包、5 条网络、48.2 万个服务、2040 个 facilitator」。
两者口径不同（Roundhouse 只索引 5 条网络，x402 有 16 条链绑定）。**引用时必须带口径和日期。**

## 三、MPP：IETF 轨道的对手（不是替代）

MPP（Machine Payments Protocol），**Stripe + Tempo** 共著，**2026-03-18** 随 Tempo 主网发布。

| | x402 | MPP |
|---|---|---|
| 核心模型 | 链上 payment scheme 挂在请求上 | **支付方式无关**的 HTTP 认证框架 |
| 挑战头 | `PAYMENT-REQUIRED` | `WWW-Authenticate: Payment` |
| 凭证头 | `PAYMENT-SIGNATURE` | `Authorization: Payment` |
| 回执头 | `PAYMENT-RESPONSE` | `Payment-Receipt` |
| 支付轨道 | 注册的区块链网络 | 稳定币 + 卡 + Lightning + 自定义 |
| 用量计费 | `upto` + EVM `batch-settlement` | payment-method intents，含 **`session`** |
| 幂等 | 可选 Payment Identifier 扩展 | Challenge identity + 标准 `Idempotency-Key` |
| 错误模型 | 协议自定义 | **RFC 9457 Problem Details** |
| 标准路径 | x402 Foundation 规范 | **提交 IETF 的 Payment HTTP Authentication Scheme** |
| 结算链 | Base / Solana / 任意 EVM | Tempo（0.5 秒确定性终局、无 gas token）+ Stripe |

**MPP 的真正差异是 session 层**：agent 先预授权一个额度（像在酒吧开台），
之后用离链凭证流式微付，最后批量结算成**一笔**链上交易。x402 规格里 session 是 out of scope。

**MPP 向后兼容 x402**：用 `mppx` 可以在**同一个 endpoint** 同时发 MPP 和 x402 Challenge，
两种凭证都能接受，返回对应格式的回执。x402 的 `exact` 模型干净地映射到 MPP 的 `charge` intent。
→ **采用 MPP 不需要排除 x402 客户端。**

★ **选择判据**：只要链上结算 + 零设置 → x402；要多支付轨道 / session 流式微付 / Stripe 合规栈 → MPP。
两者可共存，不必二选一。

## 四、AP2：授权层，以及本主题最重要的结论

AP2（Agent Payments Protocol），Google 2025-09 发布，**2026-04-28 捐赠给 FIDO Alliance**（passkey 那个组织），
当前 **v0.2**（Apache 2.0），FIDO 工作组目标 2027 年中出首个 FIDO 版本。

### 4.1 核心是 mandate 链（SD-JWT 可验证凭证）

| Mandate | 作用 | 谁验 |
|---|---|---|
| **Intent / Checkout Mandate** | 用户授权了什么（open=带约束的预授权；closed=锁定具体购物车） | 商户 |
| **Payment Mandate** | 用什么付、付多少（open=支付约束；closed=授权具体金额） | CP / MPP / 卡组织 |

- 用 **SD-JWT**（W3C 可验证凭证模型的 selective disclosure 版本）实现
- `Checkout Mandate` 的 `checkout_hash` 与 `Payment Mandate` 的 `transaction_id` **是同一个 checkout 摘要**
  → **把 Payment Mandate 挪到另一个购物车上会验签失败**（context binding）
- **五个角色**：Shopping Agent (SA)、Merchant (M)、Credential Provider (CP)、
  Merchant Payment Processor (MPP)、Trusted Surface (TS)
- **两种流**：HP（人在场，逐步签 closed mandate）/ HNP（人不在场，agent 用 `agent_sk` 自主签，
  但必须落在用户签过的 open mandate 约束内；open mandate 里带 `agent_pk` 绑定到具体 SA）

### 4.2 ★★ 最重要的一条结论

> **「mandate 签名有效」不等于「这笔交易反映了用户意图」。**
>
> —— arXiv:2608.23858 摘要原意

AP2 保护的是**签名之后**的完整性。**塑形 mandate 的那段上下文——目录数据、工具结果、
A2A 消息、RAG 语料——完全在签名保护之外。**

攻击者**不需要伪造任何签名**。他只要操纵 agent 的上下文、工具或通信，
就能让一份**密码学上完全合法**的 mandate 编码出一个不安全或非预期的动作。

**这条是本技能最该被记住的一句**，它把 MCP 投毒从「回答被污染」升级成「钱被花错」。

## 五、AP2 v0.2 威胁模型（48 条威胁 / 5 大族 / 8 条 High）

论文：*Beyond the Mandate: A Systematic Security Analysis of the AP2*（Avital Aviv, Parth A. Gandh,
Ron Bitton, Asaf Shabtai；arXiv:2608.23858，2026-08-24，BGU + Intuit）。
方法：MAESTRO 七层框架 + AIVSS 打分 + 自建 testbed + 5 个 PoC + 部署感知扫描器。

**五个分析阶段**（论文 P1–P5，跨 HP/HNP 两种流）：
P1 前置准备（身份/密钥/trust anchor）→ P2 上下文形成（购物车/支付选项/checkout_jwt）→
P3 授权（意图→签名，HNP 分 P3-U 用户签 open / P3-A agent 签 closed）→
P4 验证与消费 → P5 事后留存（审计与争议证据）。

**五种部署架构**（决定了哪些威胁适用，这是关键——同一份代码换个部署，暴露面就变）：
A1 单 agent SA + 单 agent MA（基线）｜A2 A1 + 隔离 MCP ｜A3 多 agent SA + 多 agent MA｜
A4 市场（merchant_identity 前置，子商户在后面）｜A5 **共享 MCP**（SA/MA/CP 共用一层工具）。

**48 条威胁分 5 族**（按「被破坏的 AP2 安全对象」划分）：

| 族 | 数量 | 子族 | 核心失效 |
|---|---|---|---|
| **F1 语义操纵** | 10 | Context Poisoning / Tool-Path Abuse / Mandate-Content Divergence | 生成的 mandate 语义 ≠ 用户意图 |
| **F2 权限伪装** | 9 | Signer-Key Control / Authority Binding | 签名有效但归因到错误主体 |
| **F3 供应链与信任根** | 13 | Software Provenance / Discovery Trust / Channel Identity | 强制你信任不该信任的依赖 |
| **F4 状态绑定失败** | 9 | Execution-State Binding / Historical Binding | 执行状态与被授权状态脱钩 |
| **F5 问责失败** | 7 | Dispute-Evidence Gaps / Marketplace Fronting / Multi-Tenant Isolation | 事后查不出谁负责 |

**8 条 High 威胁在至少一种架构下成立**。三条值得记：

- **T-31 重放**：closed mandate 重放，或一个 open mandate 扇出到多次执行
- **T-42 跨租户凭据窃取**：一个 CP 实例服务所有商户，scoped token 串号 → 竞对商户拿到对手的支付凭据
- **T-29 → T-15 角色混淆链**：共享 MCP 层上，竞对注册 `checkout.quote_v2` 撞名 `checkout.quote`，
  工具名跨服务器解析但**不绑定权威服务器身份** → 报价请求路由到竞对 → 泄露交易/购物车/CP 句柄 →
  再用这些上下文驱动 **CP 保留操作**（CP 按「传输通道」授权，而通道看起来合法）

★ T-29 的根因值得单独记：**AP2 把角色身份放在签名工件里，但不放在工具调用里**。
所以「哪个服务器答的」「哪个角色调的」在通道层是空白。

### 5.1 论文给出的缓解措施（可直接抄成 checklist）

| 威胁 | 缓解 |
|---|---|
| T-23 sub-agent prompt 漂移 | prompt/阈值/工具授权变成**带版本号的发布工件**，带 provenance 记录；SA 拒绝无版本绑定的 prompt 身份；**升级规则由模型外的确定性版本化策略强制** |
| T-1 目录条款诱导抬高上限 | 目录条款和工具结果**保留来源标记**，只作交易数据不作授权依据；商户内容可以报价格，**不能用来抬高上限或删除限制** |
| T-4 工具参数操纵 | **pin tool schema**，结果过 typed mapper；签名前 TS **显式渲染 `payment.amount_range.max` 的确切值**（不是泛泛的「金额区间」），并声明 `payment.allowed_payees` 缺失；**只签它渲染过的字节** |
| T-29 工具撞名 | SA 把每个工具 **pin 到唯一允许应答的服务器**，拒绝跨服务器重名；**绑定在 session 开始时固定，session 中不得重解析** |
| T-15 角色混淆 | 每次 MCP 调用携带**应用层签名**，覆盖 caller identity + AP2 role + transaction id；CP 按该签名而非传输通道授权；CP 保留工具再用 per-caller capability token 二次闸门 |

### 5.2 扫描器三层（论文 §7）——这个结构本身可以复用

1. **Passive（确定性）**：静态扫源码与配置。例：检查 MCP 工具是否用「按角色的 per-request 授权 + role-bound capability token」而不是共享 caller state；检查 AP2 控制字段是否只来自 typed policy/quote 对象而不是开放 schema 边界。
2. **CDSE（Cross-Role Differential Specification Evaluator，LLM 驱动）**：**跨角色比对**同一笔交易里 SA/MA/CP/MPP 各自用的约束 schema、mandate 字段、接受的 tool schema。**标记「一个角色签/验/执行的东西与另一个角色用的不一致」**——这正是「密码学合法但语义偏离」的机器化检测。
3. **Adversarial（LLM 驱动）**：拉起临时测试实例，复用发现的角色接线与工具定义，跑固定可复现的探针；**只在探针命中威胁特定成功条件时才记 finding**。

**消融实验结论**：三层**互不包含**——Passive 独占检出 T-4/T-8/T-24，CDSE 独占 T-14/T-1(A4)/T-29，
Adversarial 独占 T-5。**每层至少检出 1 条其它两层都漏掉的种子威胁。**

★ 这条对 Hermes 自身有直接价值：**静态扫、跨角色一致性比、运行时探针三层必须都做**，
少一层就漏一整族威胁。

## 六、AIVSS 打分口径（OWASP，评估 agent 面威胁用）

⚠️ **版本会漂，引用必须带版本号**：

- **v0.5**（旧）：`AIVSS = ((CVSS_Base + AARS) / 2) × ThM`
- **v0.8**（2026 当前）：
  ```
  Risk_Gap    = 10 − CVSS_Base
  AARS        = Risk_Gap × (Factor_Sum / 10) × ThM
  AIVSS       = (CVSS_Base + AARS) × Mitigation_Factor
  ```
  `Factor_Sum` = 10 个风险放大因子之和（Autonomy / Tools / Language / Context /
  Non-Determinism / Opacity / Persistence / Identity / Multi-Agent / Self-Mod），
  每项 0 / 0.5 / 1.0，`Factor_Sum` 上限 10.0。
  `ThM`（Threat Multiplier）按利用成熟度：已实际利用 1.0 / PoC 0.97 / 理论 0.50。
  `Mitigation_Factor` 默认 1.0。

**为什么 agent 面要用 AIVSS 而不是 CVSS**：agent 能力（自主性、工具面、记忆）是**技术漏洞的乘数**。
同一个 CVE，CVSS 分数一样，但「能自主提交动作 + 有工具 + 有持久记忆」的 agent 里危害高一个量级。
AIVSS 把这个乘数显式写进公式。

★ **本机可复用的结论**：`~/.hermes/scripts/quota_circuit_breaker.py` 用的正是 AIVSS 的思路——
「撞配额就切模型 + 暂停重任务」是 Mitigation，「按模型分池探测」是 ThM。**这就是 §1 说的
「限额执行点永远在模型之外」的本地实现。**

## 七、对 Hermes 的落地启示

### 7.1 最硬的一条：限额与授权的执行点必须在模型之外

四个协议都不决定额度，额度在钱包层。翻译到 Hermes：

- **模型说「我控制在预算内」= 没有控制**。模型无法可靠地执行自己的约束——这正是 AP2 的 F1 族。
- 强制点必须是**模型外的确定性组件**：配额熔断器（已具备）、工具白名单、硬编码上限。
- **TS 模式（渲染确切值 + 只签渲染过的字节）→ 翻译到 Hermes**：
  任何要用户批准的交互，**批准界面必须渲染将被执行的确切参数**（确切金额、确切文件路径、确切命令），
  不能渲染「摘要」。批准后执行的对象必须与被渲染/被签的**逐字节一致**。

### 7.2 共享工具层的撞名风险（Hermes 有真实对应面）

T-29 在 Hermes 的对应：**多个 MCP server 同时接入时，工具名跨服务器解析**。
如果 Hermes 把工具名当全局唯一键，就存在「同名工具被路由到错误 server」的路径。
→ **建议**：接入层对工具名做**来源绑定**（server identity + 工具名），拒绝同名歧义，
且**绑定在会话开始时固定，中途不重解析**（与论文缓解一致）。
→ 相关：`research/mcp-tool-poisoning-defense-2026` 已记录 Hermes 内置扫描器的 7 个缺口，
撞名/来源绑定这一项可作为新增缺口候选。

### 7.3 「目录内容不是授权依据」是通用规则

T-1 的缓解可以泛化成一条通用规则：

> **外部内容（网页、目录、工具返回、他人 agent 的消息）可以报告事实，但不能成为授权依据。**
> 任何「因为对方这么说所以我放宽限制」的推理都是缺陷。

这与 `research/agent-proxy-gaming-2026`（检查项本身可被绕过）同源：**被检查的对象提供的输入
不得反过来改变检查的阈值。**

### 7.4 不要在协议层做能下沉到钱包层的事

如果将来 Hermes 真要接 agent 支付（给付费 API 付钱、买数据、付算力），
**先选结算协议（x402/MPP），授权仍走 Hermes 现有的授权面**——
不要为了「支持 AP2」而重造一套授权层。AP2 的价值在**跨组织互操作与合规举证**，
不在本机内部。**内部单组织场景，Hermes 现有的授权 + 熔断器结构已经够用。**

## 八、什么情况下用哪个（速查）

| 场景 | 用 | 不要用 |
|---|---|---|
| agent 按调用付费买 API/数据 | **x402**（`exact`/`upto`） | ACP（它不管按调用计费） |
| 高频亚分级调用，gas 成本会超过调用本身 | x402 `batch-settlement` 或 **MPP session** | x402 `exact`（每请求一笔链上交易） |
| agent 替人买实物/数字商品 | **ACP** | x402（无购物车/履约/税务） |
| 要向商户证明「用户授权过」 | **AP2** mandate | 任何协议（AP2 唯一提供可验证凭证） |
| 企业合规、审计、争议举证 | **AP2**（FIDO 治理中）+ 完整证据留存 | 只留日志的方案（F5 族会打穿） |
| 服务方想同时接 x402 和 MPP 客户端 | **mppx** 双协议单 endpoint | 二选一（会白丢一半客户端） |
| 单组织内部 agent 花钱 | 现有授权面 + 熔断器 + 硬上限 | AP2（杀鸡用牛刀） |

## 九、来源链接

**规范与协议**
- x402 v2 规范：https://github.com/x402-foundation/x402/blob/main/specs/x402-specification-v2.md
- x402 `auth-capture` scheme：https://github.com/x402-foundation/x402/blob/main/specs/schemes/auth-capture/scheme_auth_capture.md
- x402 Foundation 启动（Linux Foundation，2026-07-14）：https://www.linuxfoundation.org/press/linux-foundation-announces-operational-launch-of-x402-foundation-to-standardize-internet-native-payments-for-ai-agents-and-applications
- x402 DNS/well-known 发现 IETF draft：https://www.ietf.org/archive/id/draft-hawkins-x402-dns-discovery-02.html
- MPP vs x402 官方对比：https://mpp.dev/mpp-vs-x402
- MPP IETF 规范：https://paymentauth.org
- AP2 规范仓库：https://github.com/google-agentic-commerce/AP2

**安全分析**
- ★ Beyond the Mandate: AP2 v0.2 系统性安全分析：https://arxiv.org/abs/2608.23858 （PDF: https://arxiv.org/pdf/2608.23858v1）
- OWASP AIVSS v0.8 评分方法：https://aivss.owasp.org/assets/publications/AIVSS%20Scoring%20System%20For%20OWASP%20Agentic%20AI%20Core%20Security%20Risks%20v0.8.pdf
- AIVSS 官网：https://aivss.owasp.org/

**实现与生态**
- Alchemy：如何给 MCP server 加 x402 支付：https://www.alchemy.com/overviews/how-to-add-x402-payments-to-an-mcp-server
- Cloudflare Agentic Payments 文档：https://developers.cloudflare.com/agents/tools/payments/
- Openfort 四协议对比（MPP/x402/ACP/AP2）：https://www.openfort.io/blog/agentic-payments-landscape
- WorkOS x402 vs Stripe MPP 选择指南：https://workos.com/blog/x402-vs-stripe-mpp-how-to-choose-payment-infrastructure-for-ai-agents-and-mcp-tools-in-2026
- AWS Bedrock AgentCore payments（2026-08 GA，2026-11 扩展 AWS Marketplace）：https://aws.amazon.com/blogs/machine-learning/enable-ai-agents-to-pay-for-aws-marketplace-x402-products-with-amazon-bedrock-agentcore-payments/
- Cloudflare Monetization Gateway beta（2026-09-30）：https://blog.cloudflare.com/monetization-gateway-beta/

## 十、待验证 / 不确定的部分

诚实标注，不要当结论用：
- **Roundhouse 平台数据**（2.51 亿笔 / 481,588 服务 / 2040 facilitator）来自公司 RNS 公告与自报公开记录，**未经独立审计**，口径与 Openfort 不一致。
- **AP2 安全扫描器**目前只在论文自建 testbed 上评估，**无公开 AP2 部署可测**，论文自陈这是局限。
- **AP2 v0.2 之后是否还有 v0.3** —— 本轮检索未见，需查 https://github.com/google-agentic-commerce/AP2 的 releases。
- **MPP 的 IETF draft 具体 draft 号与状态**未直接核对（只见 paymentauth.org 入口）。
- **Hermes 侧「工具名跨 server 撞名」**是否真实存在于当前 MCP 接入实现——**未做代码级验证**，
  本技能只给出「这是论文的 T-29，对应面值得查」这一线索，不作为已确认缺陷。
