---
name: agent-roundtrip-equivalence-2026
description: Use when verifying that content written to an external system read back correctly (upload/draft/API/DB round-trip). Detects silent corruption and classifies render-layer vs content-layer differences.
trigger: 回读核验/往返一致/往返等价/上传后不一致/逐章回读/silent corruption/静默损坏/等价判定/草稿箱核验/平台多字/平台少字/残篇
version: "1.0"
author: saber
tags: [agent, equivalence, round-trip, verification, silent-corruption, differential-testing]
related_skills:
  - agent-observation-fidelity-2026
  - agent-schema-contract-drift-2026
  - agent-plan-adherence-2026
  - autonomous-self-improvement
---

# 往返等价层 —— 写出去再读回来，到底等不等于

## When to Use

- agent 把内容写到外部系统（平台草稿箱 / 文档服务 / DB / 对象存储 / 邮件）后要**回读核验**
- 回读值与本地值不等，要判断「是内容坏了，还是只是口径不同」
- 上传类 cron 的验收环节（**不要**用单档「去空白后逐字相等」当唯一判据）
- 需要把差异**归因到具体类别**并给出**该做什么动作**（覆盖 / 清编辑器 / 忽略）

## When NOT to Use

- 只是要检查本地文件结构（正文区/元数据区边界）→ 用本技能的 `--selfcheck`
- 内容还没写出去、只存在本地 → 不涉及往返
- 要判定「agent 有没有按计划做事」→ 见 `agent-plan-adherence-2026`

---

## 一、这个平面是什么

「写出去再读回来」这个动作有**两个独立的失败模式**，它们长得一模一样 —— 都是「两边不相等」：

| | 失败模式 A：**口径差异** | 失败模式 B：**内容损坏** |
|---|---|---|
| 现象 | 回读 ≠ 本地 | 回读 ≠ 本地 |
| 真相 | **内容完全一样**，只是渲染层不同 | 内容真的丢了/错了/是残篇 |
| 典型触发 | 分隔线、markdown 标记、章节头行、引号样式、零宽字符、尾部换行 | 空稿、残篇、截断、编辑器残影、编码损坏 |
| 误判代价 | **无谓覆盖重传**（烧时间，可能把好内容覆盖坏） | **坏内容被放行**（上层拿到残篇，还在台账里记「已核验一致」） |
| 单档判定器会怎么办 | 报「✗ 不一致」→ 触发覆盖 | 也报「✗ 不一致」→ 但人往往归因为「口径问题」→ **放过** |

**关键洞察**：单档判定器在这两种情况下输出**完全一样**（「不一致」）。
所以它**无法**区分「该覆盖」和「不该覆盖」，而这两种决策的后果完全相反。

这跟 2026-12-28 技能里立的「0 漂移这种干净结论必须配变异测试才算数」是同一个结构：
**判据的输出不足以支撑决策，就必须分层 + 归因**。

**本机实测规模（2026-12-29）**：
- 番茄《规则怪谈》70 章 / 509,500 字符
- **60/70 章的正文区本身含独立的 `---` 分隔行**（共 2202 行）
- 23,401 个 ASCII 双引号 + 700 个 `「」` 角引号**混用**
- 现有两个核验脚本（`fq_verify_all_drafts.py` / `fq_diff_chapter.py`）用**不同口径**
  → 60/70 章在同一份本地文件上会得出**不同的本地正文**
- 上传 job 的 prompt 里描述的又是**第三种口径**（「保留 `---`」），
  与两个脚本**都不一致**

---

## 二、本机现有口径的实测结论（2026-12-29 平台实测）

在真实番茄 preview 页上回读第 1/9/10/24/36 章，与本地逐字比对：

```
             口径A 两侧保留---   口径B 两侧都去---   口径C 只去平台侧   口径D 只去本地侧
第01章         相等              相等                不等              不等
第09章         相等              相等                不等              不等
第10章         相等              相等                不等              不等
第24章         相等              相等                不等              不等
第36章         相等              相等                不等              不等
```

**结论（重要，与 cron prompt 里写的相反）**：
- **平台侧把正文里所有 `---` 都保留成了独立行**（preview 页 innerText 里可数到，
  第09章 7 个、第24章 8 个，与本地正文区里的数量一致）。
  cron prompt 说「中间的在视觉分隔里不显示」—— **实测不成立**。
- 所以「两侧都去 `---`」和「两侧都保留 `---`」**都能对上**，
  但**只去一侧必然对不上**。
- ★ **这就是两个现有脚本口径不一致的根源**：
  `fq_verify_all_drafts.py` 剔除了 `---`，`fq_diff_chapter.py` 保留了 `---`
  → 同一章，一个报一致、另一个报不一致。

> **通用教训：口径必须成对定义，并且两边都要做结构化的「平台会怎么渲染」实验，
> 不能靠「平台大概会吞掉某标记」的推测。**
> 本轮一开始就是靠推测写了 prompt 注释，实测才发现推错了。

---

## 三、工具

### 3.1 判定器：`roundtrip_equivalence.py`

```
roundtrip_equivalence.py --local 第09章.txt --platform readback.txt
roundtrip_equivalence.py --local-dir chapters/ --platform-json readback.json
roundtrip_equivalence.py --local-dir chapters/ --selfcheck     # 只做本地侧体检
```

**核心机制 = 分层阶梯（tier ladder）+ 差异归因（attribution）**

阶梯（累积、从严到宽，每级对**两侧**施加同一变换）：

| 级 | 变换 | 强度 |
|---|---|---|
| `RAW` | 原样 | STRONG |
| `RENDER` | 去分隔线 / markdown 强调 / 标题井号 / 引用前缀 | NORMALIZED |
| `HEAD` | 成对剥掉「第N章 标题」头行 | NORMALIZED |
| `WHITESPACE` | 去所有空白 | NORMALIZED |
| `QUOTES` | 引号样式归一（ASCII `"` ≡ `“”` ≡ `「」`） | NORMALIZED |
| `UNICODE` | 零宽字符 / 全角数字字母 / NFKC | NORMALIZED |

输出**最小放宽级别**（第一个相等的级）+ 等价强度（STRONG / NORMALIZED）。
**单调性自检**内置：等价集合必须是**后缀闭包**，非单调会显式告警。

归因类别 → 建议动作：

| 归因码 | 含义 | 动作 |
|---|---|---|
| `PLATFORM_EMPTY` | 平台侧为空 / 近乎为空 | `OVERWRITE` |
| `PLATFORM_TRUNCATED` | 平台侧长度 < 本地 60% | `OVERWRITE` |
| `CONTENT_TAIL_LOST` | 平台侧是本地的严格前缀 | `OVERWRITE` |
| `CONTENT_EXTRA` | 本地侧是平台的严格前缀，平台多字 | `OVERWRITE` |
| `RESIDUE_OTHER_CHAPTER` | 平台多出的内容**匹配另一章正文** | `CLEAR_EDITOR_THEN_REUPLOAD` |
| `ENCODING_CORRUPT` | 平台侧含 U+FFFD | `OVERWRITE` |
| `SEPARATOR_ONLY` | 差异仅来自分隔线/渲染标记 | `NO_ACTION` |
| `QUOTE_STYLE_ONLY` | 差异仅来自引号/全角 | `NO_ACTION` |
| `CONTENT_DIFF` | 真内容差异 | `OVERWRITE` |

### 3.2 负控：`roundtrip_equivalence_negative_test.py`

```
python3 roundtrip_equivalence_negative_test.py
```

**33 项断言，两层**：
1. **构造反例**（证明分类逻辑对）：空稿 / 残篇 / 篡改 / 多字 / 残影 / 编码损坏 /
   分隔线差异 / 引号差异 / 全角差异 / 空输入 / 纯中文 / 阶梯单调性 / **判据自身的正确性**
2. **变异真实数据**（证明链路通）：拿真章节改一个字 / 截半 / 插一段 / 加空白 /
   换引号 / 隔离目录对照 / 本地抽取器变异

**负控在本轮抓出 11 个真 bug**（详见下节），其中包括判定器**自己**的 3 个。

---

## 四、本轮踩的坑（都是真 bug，不是假警报）

### 坑 1：阶梯顺序 —— 行结构类变换必须排在「去空白」之前
第一版把 `HEAD` 排在 `WHITESPACE` **之后**。去空白会把换行全删掉，
之后再也认不出「第N章」头行 → **5/5 章全部误报「真内容差异，相似度 99.9%」**。

> **「相似度 99.9% 但判定不一致」= 几乎必然是口径 bug，不是内容 bug。**
> 这个信号本身就是一条判据：**相似度极高却报差异，先查口径，再查内容。**

### 坑 2：阶梯对称性 —— 不能只对一侧施加变换
只剥平台侧头行会**破坏单调性**（两侧原本相等，只剥一侧反而不等）。
修法：HEAD 做成**成对变换**，两侧首行都像章节头才一起剥，否则都不动。

### 坑 3：单调性自检的判据写反了（**三次才写对**）
| 版本 | 写法 | 错在哪 |
|---|---|---|
| ① | `any(not ok for ok in equals[:first_true])` | 逻辑反了：窄级为 False（正常，因为窄级更严）被判成「非单调」→ 5/5 正常章节全部误报警 |
| ② | `all(ok for ok in equals[:first_true])` | 方向还是反的：窄级**本来就应该**不等，要求它等于是错的要求 |
| ③ | `not all(equals[first_true:])` | **正确**：等价集合必须是后缀闭包 |

> **通用教训：自检断言的「方向」比实现更容易错，而且错的时候输出是「很干净的假警报」。**
> 必须用**构造的已知形状**去验证判据本身（本轮用 `[F,F,F,T,T,T]` / `[F,T,T,F,T,T]`
> 两个反例验证）—— 这就是「判据也要被负控」。

### 坑 4：本地正文抽取不能用 `rfind("\n---")`
本机 60/70 章正文区本身含 `---`（场景分隔线）。若元数据区以后也出现 `---`，
`rfind` 会切进元数据区 → 正文混进元数据 → **平台不可能有元数据** →
差异方向反转成「平台少字」→ 触发无谓覆盖。

**正确口径**：从文件尾部往回扫出**末尾连续元数据块**（非空行都以 `>` 开头，
允许夹 `---`），该块第一个 `>` 行往前回溯遇到的 `---` 才是正文边界。

### 坑 5：归因要按**信号特异性**排序
第一版把「长度比例 < 15% → PLATFORM_EMPTY」放在最前，
结果「平台侧只有一句标题 + 残篇」这种明显是**残篇**的情况被误判成 `PLATFORM_EMPTY`。
修法：**编码损坏 → 前缀关系 → 长度比例 → 渲染层 → 引号层 → 真差异**，
越具体的信号越先判。

---

## 五、论文依据

| 来源 | 关键结论 | 本技能的落点 |
|---|---|---|
| **CLI-Tool-Bench** (arXiv:2604.06742) | 多级等价度量：Exact Match → Fuzzy Match → Semantic Match，逐级放宽 | 分层阶梯 `RAW→RENDER→HEAD→WHITESPACE→QUOTES→UNICODE` |
| **Loud Failures, Quiet Failures** (arXiv:2610.10062) | **silent corruption**：调用成功、payload 形状对、内容错。agent 对显式错误察觉率 **91.3%**，对「看似合理的错值」只有 **58.8%**；给 prompt 加「检查每个结果」**没用** | 必须在**值进入上下文的地方**校验，不能靠 agent 自查；「合理但错的值」正是本技能要抓的 |
| **Verifying data survived the pipeline round trip** (tinyfiles, 2026-10-13) | 通用流水线校验（任务绿 / 行数对 / schema 合法）**看不见**保住了计数和结构的静默损坏；要在**边界取 content hash**，每级 stage 两侧各记一次 → 事后**定位到某一级** | 判定器输出两侧 **sha256** + 归因码 = 差异定位到具体 stage |
| **isloss** (arXiv:2611.15543) | 结构合法 ≠ 信息保全；要区分「目标系统本来就没法表达的损失」和「本可以保住却丢了的损失」。实测 18.5% 的翻译通过静态检查却静默改动信息 | `SEPARATOR_ONLY`（无需动作）vs `CONTENT_*`（必须动作）这条分界线 |
| **FEAGENT** (arXiv:2610.04371) | 证据台账 + 判定器返回 `EQUIVALENT / INEQUIVALENT / **UNCLEAR**`，不强行下结论 | 判定器宁可报 `DIFFERENT` + 归因，也不输出「看起来很权威的错结论」 |

---

## 六、通用化：这个平面不只番茄

任何「写出去 → 读回来 → 判断有没有丢」的流程都适用：

| 场景 | 平台侧典型渲染差异 |
|---|---|
| 番茄草稿箱 | 章节头行 `第N章 标题`；正文 `---` 保留为独立行 |
| 文档服务（Notion/飞书） | markdown 标记被吃掉/转成样式；块 ID 不可见但行结构保留 |
| DB | 类型转换（int/float/string）；NULL → 空串；时区偏移 |
| 对象存储 | 换行符 CRLF↔LF；编码 UTF-8↔GBK；压缩/分块 |
| 邮件/IM | 引用头 `>` 前缀；签名块；引用原文 `>` |
| API JSON | 字段顺序；数字 1 vs 1.0；null vs 缺失 |

**通用做法**：
1. 先做一次**真实回读实验**（不是推测），把平台侧原文落盘
2. 找出平台侧**实际**会变的渲染层（用「两侧保留 / 两侧都去 / 只去一侧」三种口径跑一遍，看哪种全等）
3. 把那个口径写进阶梯，并**成对**定义
4. 剩下的差异 → 才是真内容差异，走归因

---

## 七、给本机番茄上传链路的落地建议

当前 `fq_verify_all_drafts.py`（剔 `---`）与 `fq_diff_chapter.py`（保留 `---`）
口径不一致，且上传 job 的 prompt 描述的是第三种口径。

**建议**（未擅自改动生产脚本，遵守「平台操作需具体指令」的边界）：
- 两个脚本统一成「**两侧都保留 `---`**」或「**两侧都去 `---`**」—— 实测两者都能对上
- 判定改用 `roundtrip_equivalence.py`：它会输出**归因码**，把
  「口径问题」和「内容损坏」分开，直接给出该覆盖还是该忽略
- 顺带把 `RESIDUE_OTHER_CHAPTER` 接上：平台多出的内容匹配**另一章**正文时，
  动作是 `CLEAR_EDITOR_THEN_REUPLOAD`（JS 只清 DOM 不够，必须清 ProseMirror state 或重开页）
  —— 这正是 2026-12-24「第24章多 54 字 / 第36章多 58 字」的候选根因

---

## 八、脚本位置

- 仓库：`~/dotfiles/skills/research/agent-roundtrip-equivalence-2026/scripts/`
- 运行时真相：`~/.hermes/skills/research/agent-roundtrip-equivalence-2026/scripts/`
- 判定器：`roundtrip_equivalence.py`
- 负控：`roundtrip_equivalence_negative_test.py`（33 项断言）
