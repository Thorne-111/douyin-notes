# Web 版 v1 数据模型与 API 契约

状态：待确认（确认后按本文件建库、写迁移，不改现有 `src/` 之外的东西）
对应决策：ADR-0001（Flask + Vite/React，SQLite 为事实源）、ADR-0002（本机同步执行、并发 1）、ADR-0003（内嵌抓流、SenseVoice 唯一引擎）

## 0. 一页结论

| 项 | 结论 |
| --- | --- |
| 数据库 | 单文件 SQLite，`源码/data/app.db`，WAL 模式，`PRAGMA user_version` 做迁移版本 |
| 表数 | 12 张：aweme / category / tag / note / note_material / note_revision / task / task_event / llm_profile / term_map / app_setting / fetch_probe |
| 端点 | 39 个 REST + 1 个 SSE；首版只需其中 16 个，其余 23 个标 v1.1（见 §3.8） |
| 事实源 | 笔记结构字段存 `note`，长文本存 `note_material`，Markdown 只在导出时生成（ADR-0001 Consequences） |
| 并发 | 单线程任务队列，串行执行；服务重启把 `running` 一律改判 `interrupted`（ADR-0002） |
| 三处老缺陷 | 全部由 schema 消灭，不靠修代码补丁（见 §1.3） |
| 存量笔记 | 不迁移，DB 首启为空 |

## 1. 数据模型

### 1.1 连接与迁移

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

迁移用 `PRAGMA user_version`：v0 → v1 建全部表 + 种子数据；后续每次加版本号，脚本 `db/migrate.py` 幂等执行。种子数据：3 个分类（AI / 编程 / 理财）、9 条术语替换表、1 条默认 `app_setting` 集合。

时间统一存 ISO 8601 带偏移的字符串（`2026-12-27T14:05:00+08:00`），SQLite 排序即时间序，避免时区换算。

### 1.2 建表 DDL

**1) aweme — 作品（元数据唯一的落点）**

```sql
CREATE TABLE aweme (
  aweme_id      TEXT PRIMARY KEY,              -- 纯数字，全系统唯一事实源
  title         TEXT NOT NULL DEFAULT '',
  author        TEXT NOT NULL DEFAULT '',
  description   TEXT NOT NULL DEFAULT '',
  source_url    TEXT NOT NULL,
  published_at  TEXT,                          -- YYYY-MM-DD，未知为 NULL
  duration_s    INTEGER,
  cover_url     TEXT,
  audio_url     TEXT,                          -- 音频流地址，最后一次拦截结果
  digg_count    INTEGER,
  comment_count INTEGER,
  collect_count INTEGER,
  share_count   INTEGER,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
```

**2) category — 分类（单层单选，必填）**

```sql
CREATE TABLE category (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  color      TEXT,                             -- 前端小圆点色号，可空
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  CHECK (length(trim(name)) BETWEEN 1 AND 20)
);
```

**3) tag — 标签（与分类正交）**

```sql
CREATE TABLE tag (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
```

**4) note — 笔记（结构字段，列表页只读这张表）**

```sql
CREATE TABLE note (
  id             TEXT PRIMARY KEY,             -- 'n_' + 12 位 hex
  aweme_id       TEXT NOT NULL UNIQUE REFERENCES aweme(aweme_id) ON DELETE CASCADE,
  category_id    INTEGER NOT NULL REFERENCES category(id) ON DELETE RESTRICT,
  title          TEXT NOT NULL,
  note_version   TEXT NOT NULL CHECK (note_version IN ('v2.0','v3.0','v3.1','v4.0')),
  summary_first  TEXT NOT NULL DEFAULT '',     -- 首条 AI 要点，卡片摘要用
  summary_count  INTEGER NOT NULL DEFAULT 0,
  has_page_text  INTEGER NOT NULL DEFAULT 0,
  has_transcript INTEGER NOT NULL DEFAULT 0,
  has_summary    INTEGER NOT NULL DEFAULT 0,
  degraded_reason TEXT,                        -- page_text_failed / transcript_failed / summary_failed / llm_not_configured
  my_thoughts    TEXT NOT NULL DEFAULT '',     -- 页面内可编辑，独立于自动内容
  created_by_task TEXT,                        -- 溯源用，不加外键（避免与 task.note_id 成环）
  deleted_at     TEXT,                         -- 软删
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);
CREATE INDEX idx_note_cat  ON note (category_id, created_at DESC);
CREATE INDEX idx_note_live ON note (deleted_at, created_at DESC);
```

**5) note_material — 笔记长文本（与 note 一对一，拆表理由见 §1.4）**

```sql
CREATE TABLE note_material (
  note_id        TEXT PRIMARY KEY REFERENCES note(id) ON DELETE CASCADE,
  page_text      TEXT NOT NULL DEFAULT '',     -- 页面文本，存全文不截断
  transcript_raw TEXT NOT NULL DEFAULT '',     -- SenseVoice 原始输出（段级换行）
  transcript     TEXT NOT NULL DEFAULT '',     -- 套用术语替换表后的展示文本
  summary_points TEXT NOT NULL DEFAULT '[]',   -- JSON 字符串数组，5–8 条
  asr_engine     TEXT,                         -- 'sensevoice'
  asr_model      TEXT,                         -- 模型目录名
  asr_ms         INTEGER,
  audio_path     TEXT,                         -- 仅当设置开启「保留音频」时非空
  fetched_at     TEXT NOT NULL
);
```

**6) note_revision — 修订（人工编辑与重跑的存档，命名避开 GLOSSARY 的「笔记版本」）**

```sql
CREATE TABLE note_revision (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  note_id       TEXT NOT NULL REFERENCES note(id) ON DELETE CASCADE,
  rev_no        INTEGER NOT NULL,
  content_md    TEXT NOT NULL,                 -- 快照：导出态 Markdown
  changed_fields TEXT NOT NULL DEFAULT '[]',   -- JSON 数组，如 ["my_thoughts","tags"]
  author        TEXT NOT NULL DEFAULT 'user',  -- user / system
  created_at    TEXT NOT NULL,
  UNIQUE (note_id, rev_no)
);
```

**7) task — 任务**

```sql
CREATE TABLE task (
  id             TEXT PRIMARY KEY,             -- 't_' + 12 位 hex
  kind           TEXT NOT NULL CHECK (kind IN ('create','resummarize','refetch')),
  source         TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web','cli')),  -- v5：来源
  share_text     TEXT,
  aweme_id       TEXT,
  note_id        TEXT REFERENCES note(id) ON DELETE SET NULL,
  category_id    INTEGER REFERENCES category(id) ON DELETE SET NULL,
  status         TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','canceled','interrupted')),
  stage          TEXT NOT NULL DEFAULT 'queued'
                 CHECK (stage IN ('queued','parse_link','fetch_meta','page_text','transcript','summary','render','done')),
  progress       INTEGER NOT NULL DEFAULT 0,   -- 0–100
  degrade_flags  TEXT NOT NULL DEFAULT '{}',   -- JSON {page_text:bool, transcript:bool, summary:bool}
  error_code     TEXT,
  error_message  TEXT,
  llm_profile_id INTEGER REFERENCES llm_profile(id) ON DELETE SET NULL,
  retry_of       TEXT REFERENCES task(id) ON DELETE SET NULL,
  queued_at      TEXT NOT NULL,
  started_at     TEXT,
  finished_at    TEXT,
  duration_ms    INTEGER
);
CREATE INDEX idx_task_status ON task (status, queued_at);
```

**8) task_event — 阶段事件（SSE 的持久化补偿，断线重连靠它）**

```sql
CREATE TABLE task_event (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- 直接当 SSE 的 event id
  task_id    TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
  type       TEXT NOT NULL CHECK (type IN ('stage','log','partial','degrade','error','done')),
  stage      TEXT,
  message    TEXT NOT NULL DEFAULT '',
  payload    TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_task_event ON task_event (task_id, id);
```

**9) llm_profile — 大模型配置（多套并存，切换即时生效）**

```sql
CREATE TABLE llm_profile (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  name             TEXT NOT NULL UNIQUE,
  base_url         TEXT NOT NULL DEFAULT '',
  model            TEXT NOT NULL,
  api_key          TEXT NOT NULL,
  temperature      REAL NOT NULL DEFAULT 0.2,
  timeout_s        INTEGER NOT NULL DEFAULT 60,
  is_active        INTEGER NOT NULL DEFAULT 0,
  last_test_at     TEXT,
  last_test_ok     INTEGER,
  last_test_ms     INTEGER,
  last_test_message TEXT,
  created_at       TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_llm_active ON llm_profile (is_active) WHERE is_active = 1;
```

**10) term_map — 术语替换表**

```sql
CREATE TABLE term_map (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  wrong      TEXT NOT NULL UNIQUE,
  right      TEXT NOT NULL,
  is_regex   INTEGER NOT NULL DEFAULT 0,       -- 1 时 wrong 按正则匹配（Latin 词用 \b 边界）
  enabled    INTEGER NOT NULL DEFAULT 1,
  hit_count  INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
```

种子 9 条（来自 A/B 报告实测错例）：`TOLKEN→Token`、`PROMT→Prompt`、`SKILE→Skill`、`ANSO PICK→Anthropic`、`大雨M模型→大语言模型`、`换决→幻觉`、`罢个→BUG`、`AZ→Agent`、`SGO→Skill`。前 5 条 `is_regex=1`（拉丁词加 `\b`、大小写不敏感），后 4 条字面替换并默认 `enabled=0`——中文单字/短词替换有误伤风险，等你实际看过笔记再逐条开。`岗→港` 这类同音错例不自动加，只作为示例出现在设置页说明里。

**11) app_setting — 设置（键值，替代散落的硬编码路径）**

```sql
CREATE TABLE app_setting (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
```

内置键与默认值：

| key | 默认值 | 用途 |
| --- | --- | --- |
| `cookies_path` | `tools/douyin-video-analyzer-skill/scripts/config.yml` 的绝对路径 | 抓流登录态 |
| `asr_model_dir` | `<本机>/models/sherpa-onnx-sense-voice-...-int8-2025-09-09` | SenseVoice 模型 |
| `vad_model_path` | `<本机>/models/silero_vad.onnx` | VAD 切段 |
| `ffmpeg_path` | win-get 安装的 ffmpeg.exe 绝对路径 | 抽音频 |
| `keep_audio` | `0` | 是否留存抽出的 mp3 |
| `page_text_prompt_limit` | `8000` | 送给大模型的页面文本上限 |
| `transcript_prompt_limit` | `6000` | 送给大模型的文字稿上限 |
| `export_dir` | 空 = 导出走浏览器下载 | 导出落盘目录 |

**12) fetch_probe — 抓流探针（抖音改版的第一现场证据）**

```sql
CREATE TABLE fetch_probe (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT REFERENCES task(id) ON DELETE CASCADE,
  strategy    TEXT NOT NULL,                   -- 'media_audio' / 'xhr_iteminfo' / 'dom'
  ok          INTEGER NOT NULL,
  http_status INTEGER,
  audio_bytes INTEGER,
  note        TEXT,
  created_at  TEXT NOT NULL
);
```

每条任务抓流时写 1–3 行。日后抖音再改版，先看这张表就知道是「没拦到音频流」还是「转写挂了」——这就是 ADR-0003 要求的契约测试在运行时的对应物。

### 1.3 三处老缺陷如何被消灭

| 老缺陷 | 现状根因 | schema 层的解法 |
| --- | --- | --- |
| 去重失效，同一作品重复生成 | `dedup` 找 `<作品ID>.md`，落盘却按标题命名 | `note.aweme_id UNIQUE`；提交任务时查 `note`/`aweme`，命中直接返回已有 `note_id` |
| 分类恒为「共 0 篇」 | `catalog` 只扫 `<分类>/`，笔记落根目录 | `SELECT count(*) FROM note WHERE category_id=? AND deleted_at IS NULL`，不扫盘 |
| 转写路径断链 | `parents[3]` 猜路径，指向不存在的 `Desktop\tools\` | 路径进 `app_setting`，启动自检（`GET /api/health`）报红绿，不再猜 |

### 1.4 两个刻意的设计取舍

- **长文本单拆一表**：`page_text` 可达 8000 字、`transcript` 可达数千字。列表页每次只看标题+首条要点，若与 `note` 同表，`SELECT` 会把大字段一起读进内存。拆表后列表查询只碰 ~200 字节/行，几千篇也不卡。
- **不存 HTML、不存渲染后片段**：`note_revision.content_md` 存的是导出态 Markdown 快照，用于回滚与对比；页面展示由 React 读结构字段自行渲染。这样换前端不用动数据（ADR-0001 Consequences）。
- **存储不截断，喂模型才截断**：`note_material` 存全文；`page_text_prompt_limit` / `transcript_prompt_limit` 只在构造 prompt 时生效。旧代码 `_TRANSCRIPT_LIMIT=2000` 的截断会截掉一半内容，Web 版改为存全文、按预算喂。

## 2. 任务状态机与阶段

```
queued ──> running ──> succeeded
              │  │
              │  ├──> failed         （不可降级的失败：链接解析失败、元数据抓不到）
              │  └──> canceled       （阶段之间检查取消标志）
              └──> interrupted       （服务重启时由启动逻辑改写）
```

阶段与进度映射（`progress` 单调递增，只用于进度条，不用于业务判断）：

| stage | progress | 页面文案 | 典型耗时 |
| --- | --- | --- | --- |
| `parse_link` | 5 | 解析分享文本 | <0.1s |
| `fetch_meta` | 10 → 30 | 打开视频页取元数据 | 3–63s（普通抓取失败才起浏览器） |
| `page_text` | 30 → 55 | 抓取页面文本 | 与上一阶段同一次浏览器时 0s |
| `transcript` | 55 → 85 | 拦截音频流并转写 | 40–90s（内嵌后目标 <75s） |
| `summary` | 85 → 97 | 大模型生成要点 | 3–15s |
| `render` | 100 | 写库 | <0.2s |

降级规则（沿用 GLOSSARY 的「降级」）：`page_text` / `transcript` / `summary` 任一失败只写 `degrade_flags` 与 `degraded_reason`，任务仍 `succeeded`，笔记版本按可用材料落到 v2.0 / v3.0 / v3.1 / v4.0。只有「作品 ID 取不到」和「元数据抓不到」才算 `failed`（没有元数据就没有笔记）。

## 3. API 契约

### 3.1 统一信封

成功：

```json
{ "ok": true, "data": { } }
```

失败：

```json
{ "ok": false, "error": { "code": "DUPLICATE", "message": "该视频已生成过笔记", "detail": { "note_id": "n_3f9a1c2b7d40" } } }
```

HTTP 状态码：200 成功 / 201 已创建 / 400 入参非法 / 404 不存在 / 409 冲突（重复、分类非空、删除活跃模型）/ 422 阶段失败 / 500 未预期。`error.code` 复用 `src/errors.py` 的既有常量（`invalid_input`、`browser_error`、`asr_error`、`summary_error`…）并新增 5 个领域码：`DUPLICATE`、`CATEGORY_NOT_EMPTY`、`TASK_NOT_RUNNING`、`LLM_NOT_CONFIGURED`、`MODEL_FILES_MISSING`。

### 3.2 任务

| 方法 | 路径 | 入参 | 返回 |
| --- | --- | --- | --- |
| POST | `/api/tasks` | `{share_text, category_id, auto_start=true}` | 201 `{task_id, aweme_id, status}`；命中重复返回 409 `detail.note_id` |
| GET | `/api/tasks` | `?status=failed&source=cli&kind=create&page=1&limit=20`（都可省略） | `{items:[{id,kind,source,status,stage,progress,aweme_id,note_id,note_title,note_deleted_at,category_name,share_text,queued_at,started_at,finished_at,duration_ms,error_code,error_message}], total, page, limit}`；`status` 非法或 `source` 不是 web/cli 返回 400；`limit` 夹在 1–100，`page` 从 1 起 |
| GET | `/api/tasks/{id}` | — | 任务全字段 + `events`（最近 50 条） |
| GET | `/api/tasks/{id}/events` | `Last-Event-ID` 头 | SSE 流，见 §3.6 |
| POST | `/api/tasks/{id}/cancel` | — | 200 `{status:"canceled"}`；已结束返回 409 `TASK_NOT_RUNNING` |
| POST | `/api/tasks/{id}/retry` | — | 201 新任务 `{task_id, retry_of}`，参数从原任务复制 |

提交任务时的判重顺序：解析 `aweme_id` → 查 `note`（`deleted_at IS NULL`）→ 命中即 409 并带上 `note_id`；查 `task` 有 `queued/running` 同 `aweme_id` → 409 `DUPLICATE` 带上 `task_id`（防止连点两次生成两条任务）。

### 3.3 笔记

| 方法 | 路径 | 入参 | 返回 |
| --- | --- | --- | --- |
| GET | `/api/notes` | `?q=&category_id=&tag=&version=&sort=created_desc&cursor=&limit=20` | `{items:[卡片字段], next_cursor, facets:{categories:[{id,name,count}], tags:[{name,count}]}}` |
| GET | `/api/notes/{id}` | — | `{note, material, tags, revisions:[{rev_no,changed_fields,created_at}], task:{id,status,duration_ms}}` |
| PATCH | `/api/notes/{id}` | `{title?, my_thoughts?, category_id?, tags?}` | 200 更新后的 note；任一项变化都写一条 `note_revision` |
| DELETE | `/api/notes/{id}` | — | 200 `{deleted_at}` 软删 |
| POST | `/api/notes/{id}/restore` | — | 200 清空 `deleted_at` |
| GET | `/api/notes/{id}/revisions` | — | `{items:[{rev_no,changed_fields,author,created_at}]}` |
| GET | `/api/notes/{id}/revisions/{rev}` | — | `{content_md}` |
| POST | `/api/notes/{id}/revisions/{rev}/restore` | — | 200，把该快照写回并生成新 rev（不删历史） |
| POST | `/api/notes/{id}/resummarize` | `{llm_profile_id?}` | 201 `{task_id}`，kind=`resummarize`：只重跑 summary + render，复用已有 `page_text`/`transcript` |
| POST | `/api/notes/{id}/refetch` | `{stage:"page_text"\|"transcript"}` | 201 `{task_id}`，kind=`refetch`：只重跑指定阶段 |
| GET | `/api/notes/{id}/export.md` | `?flavor=wiki`（省略=原格式） | `text/markdown; charset=utf-8`，`Content-Disposition: attachment`。`flavor=wiki` 时带 YAML frontmatter、切掉页面文本里的评论区、文件名 `日期-短标题.md`；默认格式不变（修订回滚依赖它的结构） |
| GET | `/api/export.zip` | `?flavor=wiki`（省略=原格式） | `notes/<分类>/<文件名>.md`；默认附带 `INDEX.md`，`flavor=wiki` **不生成** INDEX.md 且文件名带日期前缀 |
| POST | `/api/notes/{id}/tags` | `{name}` | 201 `{tags:[...]}` |
| DELETE | `/api/notes/{id}/tags/{tag_id}` | — | 200 `{tags:[...]}` |

列表项（卡片）字段固定为：`{id, aweme_id, title, author, category:{id,name}, note_version, summary_first, tags:[name], has_transcript, created_at}`——够画卡片，不带长文本。

### 3.4 分类 / 标签

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/categories` | 带 `count`（仅统计未删笔记），按 `sort_order, name` 排序 |
| POST | `/api/categories` | `{name, color?}`；重名 409 |
| PATCH | `/api/categories/{id}` | `{name?, color?, sort_order?}`；重名 409 |
| DELETE | `/api/categories/{id}` | 下有笔记返回 409 `CATEGORY_NOT_EMPTY` + `count`，前端提示先迁移 |
| GET | `/api/tags` | `?q=` 前缀搜索，带 `count` |

### 3.5 配置（大模型 / 术语表 / 设置 / 自检）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/llm-profiles` | `api_key` 脱敏为 `sk-…a1b2`，绝不返回明文 |
| POST | `/api/llm-profiles` | `{name, base_url, model, api_key, temperature?, timeout_s?}` |
| PATCH | `/api/llm-profiles/{id}` | `api_key` 省略即不改；变更后清空 `last_test_*` |
| DELETE | `/api/llm-profiles/{id}` | 删除当前活跃模型返回 409 |
| POST | `/api/llm-profiles/{id}/activate` | 事务内先全置 0 再置 1，即时生效 |
| POST | `/api/llm-profiles/{id}/test` | 用一段固定假转写发一次请求，返回 `{ok, latency_ms, message, sample_points}` |
| GET | `/api/term-map` | 全部规则 + `hit_count` |
| POST | `/api/term-map` | `{wrong, right, is_regex?}` |
| PATCH | `/api/term-map/{id}` | 改 `right` / `enabled` / `is_regex` |
| DELETE | `/api/term-map/{id}` | — |
| POST | `/api/term-map/preview` | `{text}` → `{before, after, hits:[{wrong,right,count}]}`，不改库 |
| POST | `/api/term-map/replay` | 对所有 `note_material.transcript_raw` 重算 `transcript`，返回 `{affected}`，同时把命中计数写回 `hit_count` |
| GET | `/api/settings` | 全部键值 + 每个路径型键的 `exists` 布尔 |
| PATCH | `/api/settings` | 局部更新；路径型键写入前校验存在性，不存在返回 400 并说明 |
| GET | `/api/health` | 见 §3.7 |

### 3.6 SSE 事件

`GET /api/tasks/{id}/events`，`Content-Type: text/event-stream`，`Cache-Control: no-cache`，`X-Accel-Buffering: no`。

```
id: 128
event: stage
data: {"task_id":"t_8a1b","stage":"transcript","progress":55,"message":"已拦到音频流，正在转写（406 秒）","ts":"2026-12-27T14:06:11+08:00"}

id: 129
event: partial
data: {"task_id":"t_8a1b","field":"transcript","chars":1840}

id: 130
event: degrade
data: {"task_id":"t_8a1b","field":"page_text","reason":"browser_error: 未登录，页面文本为空"}

id: 131
event: done
data: {"task_id":"t_8a1b","note_id":"n_3f9a","note_version":"v4.0","duration_ms":75400,"degraded":["page_text"]}
```

规则：

1. 每个事件先落 `task_event` 再推，`id` 就是 `task_event.id`。
2. 客户端断线重连带 `Last-Event-ID`，服务端回放 `id > Last-Event-ID` 的事件再续推，因此关页面/刷新不掉进度。
3. 任务终态（`done` / `error`）推送后服务端主动结束流；客户端收到即关闭 `EventSource`。
4. 每 15 秒无事件发一次 `event: heartbeat`，防中间层断连。
5. `partial` 只在文字稿拿到后发一次（`chars` 字数），不做逐字流式——ADR-0003 已定不做逐句处理。

### 3.7 自检 `/api/health`

```json
{
  "ok": true,
  "data": {
    "app": {"version": "1.0.0", "db": "data/app.db", "db_size_mb": 2.1},
    "python": {"version": "3.13.15"},
    "ffmpeg": {"path": "...ffmpeg.exe", "ok": true, "version": "9.1"},
    "playwright": {"ok": true, "chromium": "1.66.1"},
    "cookies": {"path": "...config.yml", "exists": true, "age_hours": 18, "last_transcript_ok_at": "2026-12-27T11:40:04+08:00"},
    "asr": {"model_dir": "...", "model_exists": true, "vad_exists": true, "bytes": 243000000},
    "llm": {"active_profile": "DeepSeek", "model": "deepseek-chat", "last_test_ok": true},
    "queue": {"running": 1, "queued": 0}
  }
}
```

任一项 `ok:false`，前端设置页顶部显示红条并给出修复提示（例如 cookies 文件缺失 → 「导出 cookies 存到 …\config.yml」）。这直接替掉 `parents[3]` 那套靠猜的路径逻辑。

### 3.8 首版范围（39 → 16）

首版只实现下面 16 个，其余 23 个标 v1.1，避免在没人用的功能上花时间：

**首版 16 个**

- 任务：`POST /api/tasks`、`GET /api/tasks/{id}`、`GET /api/tasks/{id}/events`(SSE)
- 笔记：`GET /api/notes`、`GET /api/notes/{id}`、`PATCH /api/notes/{id}`、`POST /api/notes/{id}/resummarize`、`GET /api/notes/{id}/export.md`
- 分类/标签：`GET /api/categories`、`GET /api/tags`
- 配置：`GET/POST/PATCH /api/llm-profiles`、`POST /api/llm-profiles/{id}/activate`、`POST /api/llm-profiles/{id}/test`
- 设置与自检：`GET /api/settings`、`GET /api/health`

**v1.1 的 23 个**：任务列表/取消/重试（3）、笔记软删/恢复（2）、修订列表/查看/回滚（3）、`refetch`（1）、标签增删（2）、分类增改删（3）、大模型配置删除（1）、术语表 CRUD/预览/回放（6）、`PATCH /api/settings`（1）、全库导出 zip（1）。

## 4. 前端页面 ↔ 端点映射
| 页面 | 路由 | 主要端点 |
| --- | --- | --- |
| 提交生成 | `/` | `POST /api/tasks`、`GET /api/categories`、SSE 订阅 |
| 任务抽屉（右侧，可关闭） | 任意页 | `GET /api/tasks`、`GET /api/tasks/{id}/events`、`cancel`、`retry` |
| 笔记库 | `/notes` | `GET /api/notes`、`GET /api/categories`、`GET /api/tags` |
| 笔记详情 | `/notes/:id` | `GET /api/notes/{id}`、`PATCH`、`revisions`、`resummarize`、`refetch`、`export.md` |
| 设置 | `/settings` | `llm-profiles/*`、`term-map/*`、`settings`、`health` |

首版 6 个页面/区块，对应此前敲定的「提交生成 + 笔记库检索 + 在线编辑」，批量处理不在首版。

## 5. 现有 `src/` 的处置清单

| 模块 | 处置 |
| --- | --- |
| `link_parser.py` | 原样复用 |
| `http_client.py`、`fetcher.py` | 保留为快路径：先试普通请求，失败再回退 Playwright |
| `browser_fetcher.py` | 保留元数据与页面文本能力；新增「拦截 `media-audio` 取音频流地址」，吸收上游 77 行补丁的经验（强制 CPU、只抽音频不下载视频） |
| `transcriber.py`、`asr.py` | 删除，换 `src/asr/sensevoice.py`（sherpa-onnx + VAD 切段 + 段级换行） |
| `note_writer.py` | 拆两半：`build_note()` 产出结构化字段写库；`render_markdown()` 只服务导出 |
| `catalog.py` | 删除（SQL 取代）；`INDEX.md` 不再维护 |
| `dedup.py` | 删除（`UNIQUE` 取代） |
| `summarizer.py` | 保留，配置改从 `llm_profile` 读，未配置时降级 |
| `scripts/run.py`、`开始.bat` | 保留为 CLI 降级路径，共用 `src/`，不塞 Web 逻辑 |

## 6. 已定与待定

已定（2026-12-27）：**① 不留音频**（`keep_audio=0`，要回查再开）；**② 软删**（`deleted_at`，可恢复，设置页提供清空回收站）；**③ api_key 明文存 SQLite**（不进 git、不进日志，文件在用户目录）。

待定：

4. **导出 Markdown 的粒度**：只导出单篇（本文方案），还是同时生成一份全库 `INDEX.md` 便于丢进别的工具？建议只导单篇。

确认后我按 §1.2 建库、写 `db/migrate.py` 与 `db/schema.sql`，并补一版 `tests/test_db.py`（建表幂等、UNIQUE 生效、软删不影响计数），再进第 2 步内嵌抓流。
