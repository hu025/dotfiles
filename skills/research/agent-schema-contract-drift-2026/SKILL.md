---
name: agent-schema-contract-drift-2026
description: Use when auditing scripts that hardcode DB/API/tool schemas, or when an auditor may be silently failing. Detects schema/contract drift as silent degradation.
trigger: schema drift / 契约漂移 / 契约违约 / schema_version / 表名列名硬编码 / 审计器静默失效 / silent degradation
version: "1.0"
author: saber
tags: []
related_skills:
  - agent-observation-fidelity-2026
  - agent-plan-adherence-2026
  - autonomous-self-improvement
---

# 技能契约漂移层 — schema / contract drift as silent degradation

## When to Use

- 脚本把 **表名 / 列名 / 字段路径 / 工具参数** 硬编码在代码里（SQL 字符串、JSON path、API 字段）
- 上游做了版本升级（Hermes v0.22 → v1.1.0、数据库迁移、MCP 工具改参数）
- **审计器/判定器跑出来「一切正常」但你不确定它是不是根本没干活**
- SkillGuard 类场景：技能文档引用了会变的环境事实（URL、版本、路径、配置值）

## When NOT to Use

- 纯文档类技能（没有可执行契约）
- 契约有官方 spec 且 CI 已经 gate（OpenAPI + oasdiff 已有覆盖）

---

## 核心命题：漂移在本机的真实形态不是崩溃，是「静默失效」

arXiv:2605.10990《Skill Drift Is Contract Violation》(SkillGuard) 把漂移定义为**契约违约**：
不是「值变了」，而是「值在技能里扮演的角色变了」——
注释里的版本号是噪声，pin 住的依赖版本是运维义务。

MCP 侧的实战（2026-09 公开研究）给出了漂移的运行时机制：
**描述层和结构层分开维护**，服务端改了参数类型/加必填字段/改名，
描述一个字没动 → agent 眼里「什么都没变」，但契约已经漂了。
关键推论：**agent 只看描述的检测方式必然漏**。

把这两条映射到本机：

| 层 | 漂移对象 | 失效形态 |
|---|---|---|
| SQL 契约 | 表名 / 列名 | `OperationalError` 被 `except` 吞 → 脚本报「无发现」 |
| 工具契约 | 参数 schema / 必填字段 | 适配器 silently 传旧参数 → 下游报错像模型问题 |
| 文档契约 | 引用的路径/版本/URL | 文档与实况脱节 → 后续 agent 照着错的做 |

> **本技能的核心价值：把「判定器悄悄失效」变成可检测的显式信号。**
> 因为失效的判定器给出的结论「看起来很权威」——这比崩溃危险得多。

---

## 本机实测数据（2026-12-28）

| 项 | 数字 |
|---|---|
| 扫描脚本 | 45 个含硬编码 SQL 的 auditor |
| 其中带宽 `except`（会静默吞掉 schema 错误） | **39 个 = 87%** |
| 当前**已发生**的漂移 | **0**（schema_version=35，`messages` 已被 ALTER 追加 20+ 列，但现有脚本都没引用被追加的列） |
| 唯一脚本数（去掉 dotfiles/hermes 镜像重复） | 20 |

**读法**：现在是 0，不代表安全——是**运气好**（现有脚本恰好只用了稳定列）。
下一次 Hermes 升级或 DB 迁移给 `messages` 加/改名一列，
87% 的 auditor 会在同一天集体变成「静默返回无发现」。

---

## 工具

### `scripts/schema_contract_audit.py`

审计本机技能库里硬编码的 SQL 契约。

```bash
python3 ~/.hermes/skills/research/agent-schema-contract-drift-2026/scripts/schema_contract_audit.py
python3 .../schema_contract_audit.py --json          # 机器可读
python3 .../schema_contract_audit.py --root /path/to/scripts
```

三类输出：

| kind | 含义 |
|---|---|
| `TABLE_UNKNOWN` | SQL 引用的表在任何候选 DB 里都不存在 |
| `COLUMN_UNKNOWN` | SQL 引用的列在目标表里不存在 |
| `[静默降级]` 标记 | 该文件有宽 `except`，上面的问题会被吞成「无发现」 |

### `scripts/schema_contract_audit_negative_test.py` — 26 项负控

**必须跑，全 PASS 才算审计器可信。**

```bash
python3 .../schema_contract_audit_negative_test.py
```

覆盖：真漂移必抓 / 真实安装零假阳性 / SQL 陷阱（CTE、子查询、别名、聚合函数）/
中文路径 / 静默降级识别 / 抽取器单元 / docstring 散文 / 值字面量 /
伪表伪列 / 自建表 / 多 DB 脚本。

### `scripts/schema_contract_audit_mutation_test.py` — 8 项变异测试

**这是本技能最重要的一个工具。**

负控用的是**构造的**假脚本。真安装里跑出「0 漂移」时，
「真的没漂移」和「审计器根本没读到那些脚本」输出的数字**一模一样**。
所以「0 finding」本身不可信，必须变异证伪：

```bash
python3 .../schema_contract_audit_mutation_test.py
```

做法：拿真实安装脚本 → 把一个真实列名改坏 → 必须报出 → 改回去 → 必须消失 → 换表名 → 必须报 `TABLE_UNKNOWN`。

> **通用教训：「0 漂移」这种干净结论，必须配一个变异测试才算数。**
> 没有变异测试的「0」，只能证明「没报错」，不能证明「审计链路是通的」。

---

## 写这类审计器的七个坑（全是本轮实测踩出来的）

1. **docstring 是散文，不是 SQL。**
   `"""...FROM overlapping groups..."""` 会抽出假表 `overlapping`。
   修法：AST 里把 docstring 节点 id 记下来，跳过。
   （本轮假阳性源：`resource_lease.py` 报出 `lets` / `overlapping` / `the` / `touching` 四个假表。）

2. **SQL 值字面量不是列名。**
   `AND a.role='assistant'` 里的 `assistant` 会被当成 `messages.assistant` 列。
   修法：抽表列前先把单引号串替换掉。
   （本轮假阳性源：`etd_analyzer.py` 报 `messages.assistant` 不存在。）

3. **CTE 名不是表。**
   `WITH x AS (...) SELECT ... FROM x` → `x` 被报成未知表。
   修法：先抽 CTE 名集合，从表候选里剔除。

4. **多 DB 脚本不能兜底到 state.db。**
   `failure_layer_attribution.py` 同时开 `state.db` 和 `cron/executions.db`，
   `cron_incidents` 在后者里。只查 state.db → 假阳性。
   修法：收集脚本里**所有** `.db` 字面量，逐个查，任一命中即通过。

5. **脚本自建的表不是漂移。**
   `resource_lease.py` 用 `CREATE TABLE IF NOT EXISTS` 自己建 4 张表。
   修法：从**抽出的 SQL**（不是 raw 源码）里找 CREATE，且**不能要求结尾分号**
   （`execute("CREATE TABLE ... )")` 没有分号）。

6. **`SQL_RE` 必须包含 `CREATE TABLE`。**
   否则自建表永远抽不出来 → 又被当成未知表。

7. **标识符要 Unicode 感知。**
   `[A-Za-z_][A-Za-z0-9_]*` 会把中文表名/列名全部漏掉。
   修法：`[^\W\d]\w*` + `re.UNICODE`。

> 通用教训：**审计器的假阳性率和漏报率一样致命。**
> 一个把 8 条真问题报成 40 条假阳性的审计器，会让人直接关掉它——
> 那等于把防护拆了，比没有防护更糟。

---

## 怎么给「契约漂移」做防护（不只是发现）

按 arXiv:2605.10990 的结论，把漂移定位到**可修复的文件**上，修复成功率从 10% 提到 78%：

1. **注册时记录完整 schema 指纹**（不是只有名字和描述）
2. **每次会话开始重新取 schema，与基线比对哈希**
3. **差异超阈值 → 硬停并报出 delta**（不是泛泛的「调用失败」）
4. **告警要发给 agent 的 owner**，不是只发给工具服务方的 on-call

本机可落地的最小版本：
把 `schema_contract_audit.py` 挂进「Hermes 升级后」的检查清单——
**升级前跑一次，把结果存成基线；升级后再跑一次做 diff**。

---

## 与已有技能的边界

| 技能 | 管什么 | 本技能管什么 |
|---|---|---|
| `agent-observation-fidelity-2026` | agent 能否区分「工具无结果」与「工具失败」 | **判定器自己**会不会静默失效 |
| `agent-plan-adherence-2026` | agent 有没有真做声明的计划 | 计划里的**环境契约**有没有漂 |
| `agent-context-file-effectiveness-2026` | 文档债 / 指令优先级 | 文档引用的**环境事实**是否仍为真 |
| `autonomous-self-improvement` | 自研产出验收标准 | 本技能是该验收标准的具体实现之一 |

---

## 来源

- arXiv:2605.10990 — *Skill Drift Is Contract Violation: Proactive Maintenance for LLM Agent Skill Libraries*（2026-05-09，Fan / Tian / Li / Lu）。提出 SkillGuard：把漂移定义为契约违约，只校验**角色承载的假设**；无漂移与硬负例 599 例上零误报；已知漂移精确率 100% / 召回率 76%；49 个真实技能的预注册研究里保守精确率 86%；违约可定位 → 一次修复成功率从 10% 提到 78%。附 **SkillDrift** 880 对基准。
- Prefactor / getreadyforagents — *MCP schema drift: detecting parameter changes before agent calls fail*（2026-09-05）。描述层与结构层分离维护导致「描述不变、参数指纹变」；三个检测点（注册时 / 每次会话前 / proxy 层）；schema registry + 哈希比对 + 差异超阈值硬停。
- FlareCanary / buildwithfern — API schema drift 四类检测法（spec-to-spec / spec-to-reality / reality-to-reality / traffic-based）与 oasdiff / Spectral 工具链。

## 本机实况

- state.db `schema_version = 35`；`messages` 表 30 列，其中 20+ 列由 ALTER 追加（`observed` / `effect_disposition` / `tool_call_uid` / `message_uid` 等）
- `sessions` 表 68 列，同样含大量 ALTER 追加列（`runtime_revision` / `transcript_revision` / `prompt_cache_clock` …）
- 涉及 DB：`~/.hermes/state.db`（主）、`~/.hermes/cron/executions.db`（cron 审计）
