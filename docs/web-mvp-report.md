# 网页版最小闭环报告（第 4 步）

日期：2026-12-27　　范围：本机 localhost 单人自用，浅色文档风，Flask + Vite/React + SQLite + 异步任务 + SSE。

## 一、这一轮交付了什么

| 层 | 文件 | 说明 |
| --- | --- | --- |
| 数据层 | `db/schema.sql`、`db/migrate.py`（**v4**） | 13 张表；本轮修掉软删与唯一约束冲突 |
| 访问层 | `api/repo.py` | 全部 SQL 集中，`api_key` 输出脱敏 |
| 执行层 | `api/runner.py` | 单线程队列，六阶段：parse_link → fetch_meta → page_text → transcript → summary → render |
| 接口层 | `api/app.py` | 16 个首版端点，统一信封 `{ok,data}` / `{ok,error}`，SSE 支持 `Last-Event-ID` + 15s 心跳 + 终态关流，托管 `web/dist` |
| 前端 | `web/`（Vite 5 + React 18） | 提交卡、任务进度卡、笔记库（搜索/分类/标签）、笔记详情（分类、标签、导出、我的思考） |
| 测试 | `tests/test_api.py`、`tests/test_db.py` | 全量 **122 passed, 1 skipped** |
| 工具 | `scripts/ui_shot.py`、`启动网页.bat` | Playwright 截图验收；一键起服务 |

## 二、实测证据

一次完整跑通（作品 `7693491362343226662`，406.8s 音频）：

```
13:17:59 parse_link  解析分享文本
13:17:59 fetch_meta  打开视频页取元数据
13:18:56 page_text   页面文本 233 字        ← 浏览器 + 拦流 57s
13:18:56 transcript  正在转写音频
13:19:08 partial     文字稿 3311 字 / 32 段  ← SenseVoice 12.2s
13:19:08 degrade     summary 未配置大模型，跳过 AI 要点
13:19:08 done        笔记已生成（v3.1，分类=编程）
```

* 端到端 69 秒，SSE 逐条按时推送（15.1s / 30.1s / 45.2s 各一次心跳），无前端报错。
* 落库检查：`note_version=v3.1`、`degraded_reason=summary`、`asr_engine=sherpa-onnx SenseVoice int8 / cpu`、`asr_ms=12228`，术语替换命中 13 处。

## 三、本轮实跑发现并修掉的 3 个真问题

1. **版本号被降级**：`note_version_for` 原来「没 AI 要点就 v2.0」，导致有页面文本也有文字稿的笔记被打成 v2.0。改为只按材料判定（v4.0 = 页面+文字稿+要点，v3.1 = 有页面文本，v3.0 = 只有文字稿），缺材料交给 `degraded_reason` 表达。
2. **前端读错字段**：`asr_engine` / `asr_ms` 在 `note_material` 不在 `note`，详情页原来显示「SenseVoice · —」的假数据，已改读 `material.*`。
3. **软删之后再也抓不回同一作品**：`note.aweme_id` 是列级 `UNIQUE`，软删的行仍占位，重抓直接 `IntegrityError: UNIQUE constraint failed: note.aweme_id`。迁移 **v4** 重建 `note` 表，换成部分唯一索引 `WHERE deleted_at IS NULL`；同时 `init_db` 在跑迁移期间关外键（否则 `DROP TABLE note` 会级联删掉 `note_material` / `note_tag` / `task.note_id`），并补了回归测试。

## 四、还没做（诚实清单）

* 分类现在可在页面增删改（第九节）；标签、术语表同样已上页面。
* 命令行链路 `scripts/run.py` / `src/transcriber.py` 仍走外部 `extract_douyin.py`，尚未切到 `src/fetch/session.py` + `src/asr/sensevoice.py`（ADR-0001 要求保留 CLI，但底层还没换）。
* 页面文本只有 233 字（抖音页面正文本身就短）。**按 ADR-0004 不扩抓评论区与作者**：笔记只取视频自述内容，要点质量靠转写与术语表，不靠外围信息。
* 修订能看 diff、能回滚，但没有「并排视图 / 只回滚单个字段」；回滚是整份内容覆盖（标题、我的思考、要点、标签）。

## 五、接入 DeepSeek 后的复验（同日）

库里写入 `llm_profile`：`DeepSeek / deepseek-chat / https://api.deepseek.com`，`is_active=1`，`timeout_s=90`。api_key 按决策明文存 SQLite，列表接口只回 `sk-…b5e2` 这类脱敏值。

* `scripts/resummarize.py` 给旧笔记补要点：**8 条**，v3.1 → **v4.0**，同时写入 `note_revision` 第 1 修订。
* 全链路重跑（同一作品，先软删旧笔记）：**73.7 秒**完成，阶段包含 `summary 大模型生成要点`，落库 `v4.0`、`summary_count=8`、`degraded_reason=NULL`，没有任何降级事件。
* 真实抓到的坑：`app_setting` 里的 `page_text_prompt_limit=8000` / `transcript_prompt_limit=6000` 原先没有生效，长视频会把 prompt 撑爆；已在 runner 里接上 `_clip()`，`scripts/resummarize.py` 用同一套截断规则。

## 六、按顺序补齐的三件事（同日，第三批）

| # | 能力 | 实现 | 实测 |
| --- | --- | --- | --- |
| 1 | PATCH 写修订 | `repo.update_note` 对比 `title / my_thoughts / category_id / tags / note_version / summary_count / summary_points`，有变化才 `add_revision`，内容由 `api/render.py:note_to_markdown` 统一生成 | 改一次「我的思考」→ 修订 1 版（`user`）；同内容重复保存不再造空修订；再改一次 → `rev_no` 2、1 倒序 |
| 2 | `POST /api/notes/{id}/resummarize` | 复用任务队列（`kind='resummarize'`），`TaskRunner._run_resummarize` 只重问模型、不动抓流与转写，写回 note + note_material + 修订，并更新 `llm_profile` 测试状态 | 3.6 秒完成，8 条新要点，修订数 1 → 2，页面「重新总结」按钮可见 |
| 3 | `GET /api/export.zip` | 一次性快照：`notes/<分类>/<标题>.md` + 即时生成的 `INDEX.md`（链接 URL 编码、文件名去掉 `#`） | 6.6KB，1 篇 → `notes/AI/AI大模型面试：一次讲透八大AI核心概念 _人工智能 _AI …md` + `INDEX.md` |

新增端点：`GET /api/notes/{id}/revisions`、`POST /api/notes/{id}/resummarize`、`GET /api/export.zip`。首版端点从 16 个涨到 19 个，`api/render.py` 成为单篇导出 / 修订存档 / zip 快照三处的唯一渲染出口。全量测试 **130 passed, 1 skipped**。

## 七、第四批：修订可视化 + 设置页 + 标签治理（同日）

| 能力 | 实现 | 实测 |
| --- | --- | --- |
| 修订对比 | `GET /api/notes/{id}/revisions/{rev_no}` 返回全文 + `difflib` 生成的 unified diff（对比「现在」） | 点 r1「对比现在」→ 逐条显示 `-旧要点` / `+新要点`，控制台零报错 |
| 修订回滚 | `POST /api/notes/{id}/revisions/{rev_no}/restore`；`api/render.py:parse_note_markdown` 把存档 md 解回字段（标题 / 我的思考 / 要点 / 标签），回滚本身再存一版 `restore` 修订 | 回滚后内容回到旧值，修订数 2 → 3，最新一条 author=`restore` |
| 大模型配置管理 | `POST/PATCH/DELETE /api/llm-profiles`、`/activate`、`/test`；`/test` 真发一次最小请求并回写 `last_test_*` | 页面「测试」显示`连通 3603ms · resummarize ok（8 条）`；PATCH 传空 key 不会覆盖原 key |
| 设置项 | `PATCH /api/settings` 白名单（4 个路径 + 2 个提示词上限 + `keep_audio` + `export_dir`），路径不存在直接拒绝 | 写 `transcript_prompt_limit=4000` 生效；写 `Z:\nope` 被 400 拒掉 |
| 标签治理 | `PATCH /api/tags/{id}`（改名，撞名自动合并）、`DELETE /api/tags/{id}`（只解绑不删笔记） | `#Agent` 改名成 `#AI` → 合并成 1 个标签，笔记上只剩 `AI` |

界面新增：右上角「设置」抽屉（大模型 / 路径与参数 / 标签 三个 tab）、笔记页「修订历史」区块。API 端点从 19 涨到 25 个，全量测试 **147 passed, 1 skipped**。

## 八、第五批：术语表管理 + 回刷（同日）

原先错听词只能改库里的种子数据、并且要重抓重转才能生效。这一批把术语表做成可维护的一等公民。

| 能力 | 实现 | 实测 |
| --- | --- | --- |
| 规则 CRUD | `GET/POST /api/terms`、`PATCH/DELETE /api/terms/{id}`；`repo.list_terms/create_term/update_term/delete_term/bump_term_hits` | 新增 `TALKEN → Token` 返回 201，列表 18 → 19 条（启用 15） |
| 预览 | `POST /api/terms/preview`（不落库），复用 `src/asr/terms.py:apply_terms`，返回 before / after / 命中明细，并遵循词边界规则（`tokenizer` 里的 `token` 不被误伤） | 样例文本命中 2 条：`PROMT×1`、`TALKEN×1`，输出 `Token` / `Prompt` 正确 |
| 全库回刷 | `POST /api/terms/replay`：`dry_run=true` 只报扫描数与待改数；真刷只对「变了」的笔记写库，并 `add_revision(author='replay-terms')`，最后累加 `hit_count` | dry-run 扫描 1 篇需改 0（该笔记抓取时已套过术语），且确认 dry-run 未写库；新增规则后单篇重刷 `changed=1`，`TALKEN` 残留 1 → 0，新增修订 r3（`replay-terms`，字段 `["transcript"]`）；第二次重刷 `changed=0`，幂等 |
| 前端 | 设置抽屉新增「术语表」tab：预览框 + 预览替换 / 全库预览影响 / 全库重刷 + 规则列表（启停、删除、命中次数、词边界标）+ 新增表单；笔记页「重刷术语」按钮 | 截图 `logs/ui/08-settings-terms.png`，控制台零报错 |

踩到的坑：Flask 路由函数名 `preview_terms` 与 `src/asr/terms.preview_terms` 同名，导入时被后者覆盖，改为别名 `preview_term_rules` 才正常。

API 端点 25 → 30 个，全量测试 **158 passed, 1 skipped**。

## 九、第六批：分类 CRUD（同日）

分类此前只能靠种子数据，改一次就得开 SQL。现在和标签同级。

| 能力 | 实现 | 实测 |
| --- | --- | --- |
| 新增 | `POST /api/categories`，名字必填、1–20 字、唯一，`sort_order` 自动取 max+1 | 新增「英语」→ 201，id=4，color 落库 |
| 改名 / 换色 / 排序 | `PATCH /api/categories/{id}`；与 schema 的 `CHECK length(trim(name)) BETWEEN 1 AND 20` 一致；撞名 409（分类不合并，跟标签不同） | 改成「英语六级」→ 200；再建同名 → 409 |
| 删除 | `DELETE /api/categories/{id}`：分类下有笔记 → 409 并回报篇数；只剩一个分类 → 409「至少要保留一个」 | 删 `AI`（1 篇）→ 409「「AI」下还有 1 篇笔记，先把它们改成别的分类」；删空的「英语六级」→ 200 |
| 前端 | 设置抽屉新增「分类」tab：色块 + 名称 + 篇数、inline 改名、删除按钮（有笔记或只剩一个时置灰）、新增表单（名称 + 5 种预设色） | 截图 `logs/ui/09-settings-cats.png`，控制台零报错 |

新增端点 3 个（总数 30 → 33），`tests/test_categories_api.py` 6 个用例覆盖增/校验/改名撞名/换色排序/删除守卫/有笔记拒删。全量测试 **164 passed, 1 skipped**。

## 十、第七批：任务历史 + source 列（同日）

之前任务只活在「当前这一次」的进度卡里，跑完就看不见了；命令行跑的更是完全不可见。这一批把任务做成可回看的历史。

| 能力 | 实现 | 实测 |
| --- | --- | --- |
| 数据 | 迁移 **v5**：`task.source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web','cli'))` + 索引，历史行按 `cli_` 前缀回填（`ESCAPE '\'`，否则 `_` 是通配符） | 正式库 v4→v5：`applied=[5]`，5 条旧任务全为 `web`；全新库直接由 `schema.sql` 建表，`_apply_v5` 先 `PRAGMA table_info` 判断，避免 `duplicate column name: source` |
| 仓库 / 接口 | `repo.list_tasks()` + `GET /api/tasks?status=&source=&kind=&page=&limit=`，联表带出 `note_title` / `category_name` / `note_deleted_at` | 单测 8 例（默认 web、cli 可筛、倒序分页、联表、非法 status/source/limit/page 400、status 过滤、迁移回填、CHECK 拒写） |
| 命令行 | `scripts/run.py:_record_cli_task` 显式写 `source='cli'` | demo 库真跑：`cli_38666eb8e984 / create / succeeded / done / 53.4s`，网页接口同一条能读到 |
| 前端 | 顶栏「任务历史」抽屉：状态 chip（全部/执行中/失败/已完成）+ 来源 chip（全部/网页/命令行）+ 15 条分页；行内显示状态、`命令行` 标记、类型、时间、耗时、标题（裁 58 字）、错误原文、「打开笔记」 | 截图 `logs/ui/10-task-history.png`、`11-task-history-cli.png`；6 行 → 命令行过滤 1 行 → 失败过滤 0 行且空态文案正确，控制台零报错 |

踩到的坑：**验证库别用 `Copy-Item`**。`data/app.db` 走 WAL，直接复制主库文件会丢掉 `-wal` 里未 checkpoint 的迁移结果，CLI 报 `table task has no column named source`。改用 `VACUUM INTO '副本路径'` 才是干净快照。

端点 33 → 34，全量测试 **178 passed, 1 skipped**。

## 十一、第八批：wiki 导出模式（同日）

目标是让笔记能直接喂给 LLM Wiki / Obsidian 这类知识库：它是把资料当 source 再由模型重建成 wiki 页的，所以「资料干不干净、元数据机器读不读得懂、文件名规不规范」直接决定 ingest 质量。

| 问题（实测存在） | 处理 | 实测 |
| --- | --- | --- |
| 页面文本里混着评论区 DOM 文本（「2月前·山东」「作者赞过」「展开1条回复」） | `clean_page_text()`：从「评论区：」整段截断，再去掉重复的「标题：」行，清洗后 <12 字则整节不输出 | 真实笔记 233 字页面文本清洗后为空，`## 页面文本` 整节消失；造一条 19 字正文仍保留 |
| 元数据在正文里，机器读不懂 | `note_to_wiki_markdown()`：`title/source/aweme_id/author/category/tags/note_version/collected_at` 进 YAML frontmatter | `yaml.safe_load` 解析通过，`tags` 是字符串数组 |
| 文件名带全角冒号、空格、`#话题` 残留 | `wiki_filename()`：去 `#话题`、去中英文标点与空格、截 24 字、前缀 `YYYY-MM-DD` | `2026-12-27-AI大模型面试一次讲透八大AI核心概念.md`；标题全是话题时退化为作品 ID |
| `INDEX.md` 被当成资料 ingest | `flavor=wiki` 的 zip **不生成** INDEX.md | zip 条目只有 1 个正文文件 |
| 要点埋在文字稿后面 | 顺序改为 要点 → 文字稿 → 页面文本（若有） → 我的思考 | 断言 `## 核心要点` 位置在 `## 视频文字稿` 之前 |

界面：笔记详情多一个「导出 Wiki 版」，顶栏多一个「导出 Wiki zip」；截图 `logs/ui/12-wiki-export.png`，控制台零报错。
默认格式**一行没动**（`## 元数据`、`#话题` 行照旧），因为修订回滚要靠它解析——这条专门加了回归测试。

新增 `tests/test_wiki_export.py` 10 例，全量测试 **188 passed, 1 skipped**。

## 十二、第九批：提交框内联新建分类（同日）

原来分类下拉里只有种子的 AI / 编程 / 理财 三项，想换分类必须先开设置抽屉 → 分类 tab → 新建 → 回来选，四步。现在下拉末尾多了「+ 新建分类…」，选中就地展开输入框。

| 行为 | 实测 |
| --- | --- |
| 选「+ 新建分类…」→ 下方展开输入框（自动聚焦、`Enter` 提交、`Esc` 取消），此时「开始整理」置灰，避免把笔记提交到还没建成的分类 | 展开正常，输入框聚焦 |
| 建好后自动选中新分类、刷新左侧分类 chip、并给一句提示「已新建分类「电子信息」，这次笔记就存到它下面」 | 下拉 `AI/编程/理财/电子信息/+ 新建分类…`，选中值=电子信息 |
| 重名直接报库里的错误原文，不静默 | 再建「临时测试分类」→ 「分类「临时测试分类」已存在」（409） |
| 起名前不知道合不合法 | 复用 `POST /api/categories` 的校验：1–20 字、唯一；输入框 `maxLength=20` 先挡一层 |

顺手修的下拉宽度：原来固定 108px，像「临时测试分类」这种 6 字名会被截成「临时测试分…」，改成 140px。

截图：`logs/ui/13-new-category.png`（展开态）、`logs/ui/15-selected-new.png`（建好并选中后）。测试用分类验完即用 `DELETE /api/categories/{id}` 删掉，库里没留垃圾。

## 十三、怎么用

```bat
启动网页.bat                  :: 起服务并打开 127.0.0.1:5178
cd web && npm run dev         :: 前端热更新（5179，代理 /api 到 5178）
py -3 -m pytest -q            :: 全量测试
py -3 scripts\ui_shot.py      :: 重新截图到 logs/ui/
py -3 scripts\resummarize.py  :: 给缺要点的笔记补 AI 要点（--note / --dry-run）
py -3 scripts\check_e2e.py    :: 打印最近一次任务的事件与笔记摘要
py -3 scripts\check_step3.py  :: 验证修订 / resummarize / zip 快照三件事
py -3 scripts\ui_shot_admin.py :: 截图设置抽屉与修订对比
py -3 scripts\check_terms.py   :: 验证术语预览 / dry-run / 重刷 / 幂等
py -3 scripts\ui_shot_history.py :: 截图「任务历史」抽屉（可传 base，如 http://127.0.0.1:5182）
```
