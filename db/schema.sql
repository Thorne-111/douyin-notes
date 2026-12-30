-- douyin-notes Web 版 v1 数据模型
-- 由 db/migrate.py 以 executescript 方式执行；版本号写在 PRAGMA user_version。
-- 设计说明见 docs/design/0001-data-model-and-api.md

-- 1) 作品：元数据唯一落点，aweme_id 是全系统事实源
CREATE TABLE IF NOT EXISTS aweme (
  aweme_id       TEXT PRIMARY KEY,
  title          TEXT NOT NULL DEFAULT '',
  author         TEXT NOT NULL DEFAULT '',
  description    TEXT NOT NULL DEFAULT '',
  source_url     TEXT NOT NULL,
  published_at   TEXT,
  duration_s     INTEGER,
  cover_url      TEXT,
  audio_url      TEXT,
  digg_count     INTEGER,
  comment_count  INTEGER,
  collect_count  INTEGER,
  share_count    INTEGER,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

-- 2) 分类：必填、单层、单选
CREATE TABLE IF NOT EXISTS category (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  color      TEXT,
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  CHECK (length(trim(name)) BETWEEN 1 AND 20)
);

-- 3) 标签：与分类正交
CREATE TABLE IF NOT EXISTS tag (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

-- 3.5) 笔记 ↔ 标签：横切检索的关联表
CREATE TABLE IF NOT EXISTS note_tag (
  note_id TEXT NOT NULL REFERENCES note(id) ON DELETE CASCADE,
  tag_id  INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
  source  TEXT NOT NULL DEFAULT 'auto',
  PRIMARY KEY (note_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_note_tag_tag ON note_tag (tag_id);

-- 4) 大模型配置：多套并存，同一时刻只有一套 is_active
CREATE TABLE IF NOT EXISTS llm_profile (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  name              TEXT NOT NULL UNIQUE,
  base_url          TEXT NOT NULL DEFAULT '',
  model             TEXT NOT NULL,
  api_key           TEXT NOT NULL,
  temperature       REAL NOT NULL DEFAULT 0.2,
  timeout_s         INTEGER NOT NULL DEFAULT 60,
  is_active         INTEGER NOT NULL DEFAULT 0,
  last_test_at      TEXT,
  last_test_ok      INTEGER,
  last_test_ms      INTEGER,
  last_test_message TEXT,
  created_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_active
  ON llm_profile (is_active) WHERE is_active = 1;

-- 5) 笔记：结构字段，列表页只碰这张表
CREATE TABLE IF NOT EXISTS note (
  id              TEXT PRIMARY KEY,
  aweme_id        TEXT NOT NULL REFERENCES aweme(aweme_id) ON DELETE CASCADE,
  category_id     INTEGER NOT NULL REFERENCES category(id) ON DELETE RESTRICT,
  title           TEXT NOT NULL,
  note_version    TEXT NOT NULL CHECK (note_version IN ('v2.0','v3.0','v3.1','v4.0')),
  summary_first   TEXT NOT NULL DEFAULT '',
  summary_count   INTEGER NOT NULL DEFAULT 0,
  has_page_text   INTEGER NOT NULL DEFAULT 0,
  has_transcript  INTEGER NOT NULL DEFAULT 0,
  has_summary     INTEGER NOT NULL DEFAULT 0,
  degraded_reason TEXT,
  my_thoughts     TEXT NOT NULL DEFAULT '',
  created_by_task TEXT,
  deleted_at      TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_note_cat  ON note (category_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_note_live ON note (deleted_at, created_at DESC);
-- 软删语义：同一作品只允许一条「活着」的笔记，删掉之后可以重新抓
CREATE UNIQUE INDEX IF NOT EXISTS uq_note_aweme_live
  ON note (aweme_id) WHERE deleted_at IS NULL;

-- 6) 笔记长文本：与 note 一对一，避免列表查询拖大字段
CREATE TABLE IF NOT EXISTS note_material (
  note_id        TEXT PRIMARY KEY REFERENCES note(id) ON DELETE CASCADE,
  page_text      TEXT NOT NULL DEFAULT '',
  transcript_raw TEXT NOT NULL DEFAULT '',
  transcript     TEXT NOT NULL DEFAULT '',
  summary_points TEXT NOT NULL DEFAULT '[]',
  asr_engine     TEXT,
  asr_model      TEXT,
  asr_ms         INTEGER,
  audio_path     TEXT,
  fetched_at     TEXT NOT NULL
);

-- 7) 修订：人工编辑与重跑的存档（不叫 note_version，那个词已指笔记形态）
CREATE TABLE IF NOT EXISTS note_revision (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  note_id        TEXT NOT NULL REFERENCES note(id) ON DELETE CASCADE,
  rev_no         INTEGER NOT NULL,
  content_md     TEXT NOT NULL,
  changed_fields TEXT NOT NULL DEFAULT '[]',
  author         TEXT NOT NULL DEFAULT 'user',
  created_at     TEXT NOT NULL,
  UNIQUE (note_id, rev_no)
);

-- 8) 任务：一次「分享文本 → 笔记」的异步执行
CREATE TABLE IF NOT EXISTS task (
  id             TEXT PRIMARY KEY,
  kind           TEXT NOT NULL CHECK (kind IN ('create','resummarize','refetch')),
  -- 来源：网页提交 / 命令行。v5 加，历史任务列表靠它区分
  source         TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web','cli')),
  share_text     TEXT,
  aweme_id       TEXT,
  note_id        TEXT REFERENCES note(id) ON DELETE SET NULL,
  category_id    INTEGER REFERENCES category(id) ON DELETE SET NULL,
  status         TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','canceled','interrupted')),
  stage          TEXT NOT NULL DEFAULT 'queued' CHECK (
                   stage IN ('queued','parse_link','fetch_meta','page_text','transcript','summary','render','done')
                 ),
  progress       INTEGER NOT NULL DEFAULT 0,
  degrade_flags  TEXT NOT NULL DEFAULT '{}',
  error_code     TEXT,
  error_message  TEXT,
  llm_profile_id INTEGER REFERENCES llm_profile(id) ON DELETE SET NULL,
  retry_of       TEXT REFERENCES task(id) ON DELETE SET NULL,
  queued_at      TEXT NOT NULL,
  started_at     TEXT,
  finished_at    TEXT,
  duration_ms    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_task_status ON task (status, queued_at);

-- 9) 任务事件：SSE 的持久化补偿，id 直接当 event id 用于断线重放
CREATE TABLE IF NOT EXISTS task_event (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id    TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
  type       TEXT NOT NULL CHECK (type IN ('stage','log','partial','degrade','error','done')),
  stage      TEXT,
  message    TEXT NOT NULL DEFAULT '',
  payload    TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_event ON task_event (task_id, id);

-- 10) 术语替换表：把稳定错听词映射回正确术语
CREATE TABLE IF NOT EXISTS term_map (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  wrong      TEXT NOT NULL UNIQUE,
  right      TEXT NOT NULL,
  is_regex   INTEGER NOT NULL DEFAULT 0,
  enabled    INTEGER NOT NULL DEFAULT 1,
  hit_count  INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 11) 设置：路径与阈值进库，不再靠 parents[N] 猜
CREATE TABLE IF NOT EXISTS app_setting (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 12) 抓流探针：抖音改版时的第一现场证据
CREATE TABLE IF NOT EXISTS fetch_probe (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT REFERENCES task(id) ON DELETE CASCADE,
  strategy    TEXT NOT NULL,
  ok          INTEGER NOT NULL,
  http_status INTEGER,
  audio_bytes INTEGER,
  note        TEXT,
  created_at  TEXT NOT NULL
);
