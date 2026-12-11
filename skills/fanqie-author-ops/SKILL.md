---
name: fanqie-author-ops
description: 番茄作家后台操作：状态核查、草稿上传、完结申请、收益与等级查询。
version: 1.0.0
author: Luna
license: MIT
metadata:
  hermes:
    tags: [fanqie, novel, playwright, publishing]
    related_skills: [novel-writing, local-env-layout]
---

# 番茄作家后台操作

## When to Use

- 核查某本书在番茄的状态（章节数、字数、推荐状态、草稿箱）
- 把本地章节传到草稿箱 / 发布
- 申请完结、查收益、查作家等级
- 排查「断更超过7天」导致的推荐暂停

## 运行前提（两个坑，缺一个就跑不起来）

```bash
DISPLAY=:99 ~/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3.14 <script>.py
```

1. **playwright 不在 hermes venv 里**——只在
   `~/.local/lib/python3.14/site-packages/playwright`，
   必须用 `~/.hermes/tools/python-3.14.9*/bin/python3.14`。
   其它 python 跑会报 `ModuleNotFoundError: No module named 'playwright'`。
2. **playwright 自带的 chromium 不存在**（`~/.cache/ms-playwright/` 未安装），
   必须传 `executable_path='/usr/lib/chromium/chromium'`。
3. headed 模式需要 `DISPLAY=:99`（xvfb 常驻，见技能 local-env-layout）。

## 现成脚本

| 脚本 | 用途 |
|---|---|
| `fanqie_status_check.py` | 作品列表 + 已发布章节 + 草稿箱状态 |
| `fanqie_update_drafts.py` | 覆盖草稿正文（**只存草稿，永不点发布**） |
| `fanqie_upload_drafts.py` | 上传到草稿箱（**支持多书**，见下） |
| `fanqie_create_book.py` | 创建新书 |
| `fanqie_batch_setno.py` / `fanqie_set_draft_no.py` | 设置章节号 |
| `fanqie_login*.py` | 登录态维护 |

登录 profile：`~/.hermes/cache/fq_t7`（账号「砖上苔」）。

### 上传到草稿箱（多书）

```bash
FQ_BOOK_ID=<book_id> FQ_BOOK_NAME='<书名>' \
  ~/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3.14 \
  ~/.hermes/scripts/fanqie_upload_drafts.py <chapters.json> ~/.hermes/cache/fq_t7
```

`chapters.json` 格式：`{"1": {"title": "...", "body": "..."}, ...}`
—— **body 只放正文，不含 `> **爽点**` 元数据区、不含 `# 第N章` 标题行**
（标题单独放 title 字段）。

**铁律（2026-12-09 踩坑）**：**绝不手动填章号**。手填章号会让平台判定为
「连续正式章节」，「存草稿」直接落成已发布。章号输入框一律留空。

### 上传后必须回读验证

上传成功不等于内容正确。逐章打开草稿编辑页，比对：

- 平台「正文字数」vs 本地去空白字数
- 归一化空白后**全文是否完全一致**（首段/末段各截 50 字比对）

```js
// 在草稿箱页面上取全部编辑链接
Array.from(document.querySelectorAll('a[href*=publish]'))
      .map(a => ({href: a.getAttribute('href'), text: a.innerText.trim(),
                  row: a.closest('tr').innerText.replace(/\s+/g,' ').trim()}))
```

> 注意：「新建草稿」也是一个 publish 链接，比对时要跳过。

## 后台真实 API（从网络流量抓的，猜路径全是 404）

| 用途 | 路径 |
|---|---|
| 账号信息 | `/api/author/account/info/v0/?aid=2503&app_name=muye_novel` |
| 作品列表 | `/api/author/homepage/book_list/v0/?aid=2503&app_name=muye_novel&page_count=20&page_index=0&image_fmt_list=396x220` |
| 作者统计 | `/api/author/stats/author/v0/?aid=2503&app_name=muye_novel` |
| 完本续签列表 | `/api/author/income/completion_reward_list/v0/?aid=2503&app_name=muye_novel&page_count=10&page_index=0` |
| 消息通知 | `/api/author/notice/list/v0/?aid=2503&app_name=muye_novel` |

> 抓接口的方法：挂 `page.on('response')` 过滤含 `/api/` 且 `aid=2503` 的 URL。
> **不要猜路径**——`/api/author/data/book_data/`、`/api/author/income/summary/`
> 这些看着合理的路径全部 404。

## 后台页面 URL

| 页面 | URL |
|---|---|
| 首页 | `/main/writer/home` |
| 作品管理 | `/main/writer/book-manage` |
| 章节管理 | `/main/writer/chapter-manage/<book_id>&<书名>?type=1` |
| 章节预览 | `/main/writer/preview/<book_id>&<chapter_id>` |
| 作家等级 | `/main/writer/level` |
| 消息通知 | `/main/writer/message` |
| 完本续签规则 | `/main/writer/welfare?type=complete_reward` |
| **读者端书页** | `/page/<book_id>`（公开，可验证读者实际看到什么） |

> 注意：作品管理页的链接 href 在 DOM 里是**双斜杠** `//main/writer/...`，
> 拼接时要用单斜杠。

## 状态字段对照

`status` 字段含义：

| 值 | 含义 |
|---|---|
| `cold_start_ing` | 持续推荐中（冷启动流量池） |
| `book_complete` | 已完结 |
| `''` | 待审核 / 未提交 |

**注意区分「作品状态字段」和「作品管理页显示的状态」**：
两者可能不一致。作品管理页显示的是「连载中 · 已签约」还是「已完结」，
需要直接读渲染文本，不能只看 API 字段。

## 「断更超过7天」惩罚

平台通知原文：

> 因您 7 天未更新章节（以用户可阅读为准），系统已暂停本书推荐，
> 待您恢复更新后推荐可恢复。若您的作品已写完不会再新增内容，
> 请通过反馈通道与我们联系及时将作品状态改为完结。

**含义**：写完了但没申请完结 → 被当作断更 → 停推荐。
恢复方式：更新一章，或提交完结申请。

## 完本续签门槛

面向 2026-01-01 至 2026-11-04 完结的长篇，需满足：

- 番茄独家原创首发分成 + 超保底非同人
- **作者继续用同一账号创作下一部作品并成功签约**
- 基础档：≥30万字 + 连载期单书累计听读分成 ≥500元 → 最高 500元
- 进阶档：≥50万字 + ≥1000元 → 1000元
- 优质档：女频≥30w/男频≥50w + ≥3000元 → 1500元
- 巅峰档：≥50万字 + ≥6万元 → 5000元（可与其它档叠加）

## 安全约束

`fanqie_update_drafts.py` 的设计原则值得沿用：

- **只点「存草稿」，永不点「下一步/发布」**
- 每章存完立刻检查已发布列表有没有新增章节（防误发布）
- 章号输入框保持原值但要核对

任何自动化脚本涉及发布/完结这类**不可逆公开动作**，都必须走草稿箱 + 人工确认。

## 本机小说项目现状（2026-12-11）

两本书共用账号「砖上苔」和 profile `fq_t7`：

| 书 | book_id | 本地 | 平台 |
|---|---|---|---|
| 《末日一小时，我搬空超市杀穿末世》 | 7618852449217940505 | 130章完结 | 130章已发布；状态仍是「连载中·已签约」（未申请完结） |
| 《全民副本：我把邪祟搬回了家》 | 7717600008857472024 | 3章 | 3章在草稿箱，0章发布；待审核 |

**书名注意**：平台侧是「全民副本：我把邪祟搬回了**家**」，
本地目录是「全民副本：我把邪祟搬回**现实**了」——两者不一致，
以哪个为准需用户定。

## 自建审计脚本的加固要点

单章审计脚本容易漏检，以下四项都曾真实漏过：

1. **只查正文区、漏掉元数据区**——`> **爽点**` 摘要里的破折号同样不合格
   → em dash / 禁用词必须扫**全文件**
2. **乱码字符 U+FFFD**（`\ufffd`）——写盘/编码事故痕迹，肉眼难发现
   → 统计 `raw.count('\ufffd')`
3. **人名错字**——白名单式：扫描所有「姓+两字」形态，不在白名单即报错
   → 别用固定黑名单（会漏），也别把正确名放进黑名单（会误报）
4. **时间线口径**——同一事件在不同章的「几年前」可能打架
   → 关键时间锚点单独 grep 检查

**加固后必须反向验证**：故意注入一个错误，确认脚本能报出来。
不验证的加固脚本 = 不知道有没有真的在工作。
