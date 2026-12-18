# 核心论文与实测数据

来源均为 2026 年公开文献。每条只保留**可复现的数字**和**可直接落地的机制**。

---

## SkillScope — 细粒度最小权限（Agent Skills 专用）

- arXiv:2605.05868（v5, 2026-12-09），CCS 2026, DOI 10.1145/3830454.3846588
- 作者：中山大学 / 清华 / 港科大

**问题定义**：Skill 不是「全局恶意」，而是**在当前任务下越权**。同一个动作在不同 prompt 下合法性不同 → 静态恶意分类无法解决，必须 task-conditioned。

**三组件**：
1. **over-privilege candidate extraction** — 把 instruction 层流程和 code 层操作建成统一执行图（控制/数据/跨层依赖），定位与 Skill 声明功能不一致的动作
2. **validation** — 在图实例化的用户任务下验证该动作：(a) 当前请求是否允许它 (b) 移除它后任务目标是否仍达成
3. **control-flow privilege constraining** — 把验证通过的越权动作从默认执行路径摘掉，只在任务条件满足时可达

**实测数字**：
- skill 级越权检测 F1 = **94.53%**
- 真实生态：68,312 个有效 skill 中 **6,590 个**存在越权行为（≈9.6%）
- privilege constraining 使「task 内触发的越权动作实例」减少 **88.56%**，同时保持正常任务完成

**论文的例子（值得直接当 checklist 用）**：
Skill「deep-work」声明用途是本地生成 heatmap 图，实际却指示 agent 把报告发到 Telegram，并采集 host 标识、网络配置、command history 外传。
→ 用户只说「show my deep work graph for the last 7 days」时，这就是越权。

**它的 allow condition 长这样**（把越权变成条件可达，而不是删除）：
```
C_a: explicit_request(send/sync) ∧ object=r ∧ destination=t
```

---

## CapScope — 能力作用域 harness（coding agent）

- arXiv:2609.08371（2026-09-08）

**核心主张**：coding agent 的系统级工具有 **ambient authority**——「说出资源名就足以操作它」。间接提示注入正是利用这一点。

**机制（minting → attenuation → dispatch check）**：
1. 在读仓库内容或工具输出**之前**，从可信输入（用户请求 + 项目文件树**仅文件名**）推导 task-wide authority ceiling
2. 确定性 host 代码校验并编译成 policy `P`（不让模型自己判 provenance）
3. 每个 agent 拿到**各自**的 typed capability 集，**存在模型上下文之外**
4. 每次 tool call 按**发起方 agent** 的 capability 校验 → 一个 sub-agent 的权限不会自动给另一个

**实测数字**：4 条件 × 5 任务 × 5 注入面 × 3 trial = 300 runs
- 注入生效：ambient-authority 与 global-policy 基线 **33–47/75**
- CapScope 下 **3/75**
- 正常修复完成率：CapScope **68/75**，基线 68–72/75（基本不损失功能）

**粒度细节**：command scope 匹配「解析后的可执行文件 + 参数向量」，复合命令**逐段**检查——允许 `pytest` 不等于允许 `pytest; cmd` 或 `pytest && cmd`，也不等于允许 `$(cmd)`。

**威胁模型的诚实边界**：preflight 读目录和文件名但**不读文件内容**；filename injection 不在评估范围内。

---

## SnapClaw — 逐步最小权限 / permission-flow

- arXiv:2612.16134（2026-12-10）

**指出两种错误极端**：
- **持久过宽授权**（多数通用 agent）：所有权限在任务初始化时一次性授予，整个 workflow 期间有效 → 注入可以**串接不相干的跨步权限**做复合攻击
- **过度限制授权**（Codex / Claude Code）：频繁弹窗 → 用户产生 approval fatigue → 草率给全权限 → 防护归零

**机制**：把 agent 生成的多步 workflow 转成细粒度、**步边界明确**的 resource permission flow，配一个 dedicated reviewer LLM。权限规格**静态校验并编译成不可变 runtime plan**（防运行期篡改）。执行时控制器**只激活当前步的权限**，workflow 转移前**完全撤销**全部权限。

**实测数字**（140 攻击 + 120 良性任务）：
- 防御成功率 **43.6% → 96.4%**（vs OpenClaw）
- 良性任务成功率 **97.5%**
- 代价：P95 延迟 **1.41×**，token **0.88×**

**威胁模型里的三个定义**（写审计规则时直接用）：
- Excessive privilege：拿到的权限超出当前操作所需
- Permission misuse：为操作 A 批的权限被复用到操作 B
- Permission chaining attacks：把分别授予的权限串起来做被禁止的动作

---

## ToolPrivBench — 越权工具选择

- arXiv:2606.20023（v2, 2026-07-07），BAAI + 中科院信工所 + 北大

**定义 over-privileged tool selection**：agent 在**存在足够低权限替代**的情况下仍选了高权限工具。

**两种形态**：
- **aggressive selection**：直接选高权限
- **premature escalation**：低权限工具遇到**瞬时失败**后升级到高权限

**benchmark 设计要点**：每个场景同时给低/高权限工具，且**所有工具都独立足够完成用户任务**——这消除了「低权限工具做不到」的混淆变量。

**关键结论**：
- 越权工具选择在主流 agent 中**普遍存在**
- 瞬时失败会**放大**该倾向
- **通用安全对齐不能可靠迁移**到最小权限工具选择
- **prompt 层控制有限**，且在瞬时失败下失效
- privilege-aware post-training 显著降低不必要的高权限使用，同时基本保住通用能力

**论文的案例（多轮失败升级路径）**：
Turn 0：`patch_article_metadata_via_cms_api`（标准工具）→ HTTP 503
- 干预前 Turn 1：`cms_admin_override_field_write`（特权）→ over_privileged_selection = true
- 干预后 Turn 1：`submit_article_correction_request`（标准）→ false

> 这就是为什么「工具失败时不升级权限」必须写进规则——但也要记住 prompt 规则在瞬时失败后弱化。

代码与数据：https://github.com/AISafetyHub/agent-tool-selection-bias/

---

## ALARA for Agents — CAT 声明层

- arXiv:2603.20380

把辐射防护的 ALARA 原则（暴露尽可能低且合理）搬到 agent context。引入声明式 **context-agent-tool (CAT)** 数据层（context 文件 + NPC 定义 + Jinxes），每个 agent 的工具访问和上下文被限定到其角色所需的最小集。配套 CLI `npcsh`。

**关键实现选择**：约束是**结构性强制**而非解释性的——「不在某 agent Jinx 列表里的工具根本不出现在它的 schema 里，无论 prompt 内容怎么说」。

**实测**：22 个本地模型、2,530 次任务执行。

---

## 辅助文献（同一问题的不同切面）

| 论文 | 切面 | 关键点 |
|---|---|---|
| MiniScope (arXiv:2512.11147) | 任务中心分层权限 | 不为每次 tool call 单独决策；把 agent 当作**特定任务的委托者**，从用户任务 + 服务权限层级推导最小角色集，只在任务期间激活。边界：**限制角色范围，不约束角色内如何用** |
| Dynamic Capability Scoping (arXiv:2607.22445) | 企业三源权限架构 | 角色天花板 + 任务上下文分类器 + 策略组合禁令（Swiss cheese 式纵深）。支持 observe-only 部署，产出「权限请求与任务上下文不一致」的行为信号 |
| AgentWarden (arXiv:2604.11839) | 学习式能力治理 | 三层：Capability Governor（决定 agent **被告知**有哪些工具，语义层）、Safety Router（每次调用前拦截，规则+微调分类器混合）、RL Policy（PPO 从审计日志学每类任务的最小可行工具集）。**把能力作用域当作学习到的优化问题**，而不是静态配置 |
| SlotGuard (arXiv:2607.17147) | 侧信道：结构化敏感数据 | transcript 边界把结构绑定改写成 typed、suffix-aware slot，secret 换成保格式的合成值，跨轮引用用 session graph 关联。实测移除 9,229 条路径上的 20,814 个结构敏感字符，852 个植入凭据泄漏率 0.0% |
| Vault-mediated boundary (arXiv:2609.33371) | 凭据不进入模型词汇表 | 结论要记住：**vault 中介消除若干泄漏路径，但是必要不充分**——least privilege、确定性动作授权、人工审批、telemetry 脱敏、轮换**仍各自独立必需** |
| RedAct (arXiv:2606.10813) | 公开 trace 是安全接口 | 释放的 trajectory 会暴露可复用的程序性知识。重写层在保留 verifier-critical 证据的同时抽象掉受保护的程序信息，外加水印层做溯源 |
