"""建库与迁移：幂等执行，版本号记在 ``PRAGMA user_version``。

用法：
    py -3 -m db.migrate            # 建库/升级到最新版本
    py -3 -m db.migrate --check    # 只检查版本，不改库

设计见 docs/design/0001-data-model-and-api.md；本模块只负责结构，不含任何抓取逻辑。
"""

from __future__ import annotations

import argparse
import glob
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sqlite3
import sys

SCHEMA_VERSION = 5
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "data" / "app.db"
SCHEMA_FILE = Path(__file__).resolve().parent / "schema.sql"
_DOUYIN_TZ = timezone(timedelta(hours=8))

# 种子分类：name, color, sort_order
_SEED_CATEGORIES = (("AI", "#6366f1", 10), ("编程", "#0ea5e9", 20), ("理财", "#f59e0b", 30))

# 种子术语替换：wrong, right, is_regex, enabled
# 前 5 条是拉丁词，按 \b 边界正则替换；后 4 条为中文，先默认关闭，等看过实际笔记再逐条开。
_SEED_TERMS = (
    ("TOLKEN", "Token", 1, 1),
    ("PROMT", "Prompt", 1, 1),
    ("SKILE", "Skill", 1, 1),
    ("ANSO PICK", "Anthropic", 1, 1),
    ("大雨M模型", "大语言模型", 1, 1),
    ("换决", "幻觉", 0, 0),
    ("罢个", "BUG", 0, 0),
    ("AZ", "Agent", 0, 0),
    ("SGO", "Skill", 0, 0),
)

# v2 追加：2026-12-27 实跑 SenseVoice 后补的错听词（拉丁词，全部按词边界替换）
_SEED_TERMS_V2 = (
    ("TOLKN", "Token"),
    ("TOEN", "Token"),
    ("TOKN", "Token"),
    ("SKILLE", "Skill"),
    ("SKAILL", "Skill"),
    ("SCKAILL", "Skill"),
    ("ANO PICK", "Anthropic"),
    ("ANTOPIC", "Anthropic"),
    ("AENT", "Agent"),
)


def now_iso() -> str:
    """当前时间，带 +08:00 偏移，全库统一用这个形态。"""

    return datetime.now(_DOUYIN_TZ).replace(microsecond=0).isoformat()


def resolve_db_path(db_path: str | os.PathLike[str] | None = None) -> Path:
    """命令行、环境变量、默认值三级取值，返回绝对路径。"""

    if db_path:
        return Path(db_path).expanduser().resolve()
    env = os.environ.get("DOUYIN_NOTES_DB")
    if env and env.strip():
        return Path(env).expanduser().resolve()
    return DEFAULT_DB_PATH.resolve()


def _first_existing(*candidates: str) -> str:
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return candidates[0] if candidates and candidates[0] else ""


def _default_cookies_path() -> str:
    env = os.environ.get("DOUYIN_COOKIES_PATH", "")
    if env.strip():
        return env.strip()
    desktop = REPO_ROOT.parent.parent
    return _first_existing(
        str(desktop / "多agent任务流测试项目" / "tools" / "douyin-video-analyzer-skill" / "scripts" / "config.yml"),
        "",
    )


def _default_model_dir() -> str:
    env = os.environ.get("DOUYIN_ASR_MODEL_DIR", "")
    if env.strip():
        return env.strip()
    home_models = Path.home() / "models"
    matches = sorted(glob.glob(str(home_models / "sherpa-onnx-sense-voice-*")))
    return _first_existing(*(matches or ["",]))


def _default_vad_path() -> str:
    env = os.environ.get("DOUYIN_VAD_MODEL", "")
    if env.strip():
        return env.strip()
    return _first_existing(str(Path.home() / "models" / "silero_vad.onnx"), "")


def _default_ffmpeg() -> str:
    env = os.environ.get("DOUYIN_FFMPEG", "")
    if env.strip():
        return env.strip()
    found = shutil.which("ffmpeg")
    if found:
        return found
    matches = sorted(glob.glob(str(Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
                                     / "Gyan.FFmpeg*" / "**" / "bin" / "ffmpeg.exe"), recursive=True))
    return _first_existing(*(matches or ["",]))


def _default_settings() -> dict[str, str]:
    """首启写入的设置项；路径类只做「探测到就用」，探测不到留空交给设置页。"""

    return {
        "cookies_path": _default_cookies_path(),
        "asr_model_dir": _default_model_dir(),
        "vad_model_path": _default_vad_path(),
        "ffmpeg_path": _default_ffmpeg(),
        "keep_audio": "0",
        "page_text_prompt_limit": "8000",
        "transcript_prompt_limit": "6000",
        "export_dir": "",
    }


def connect(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """打开连接并设置 WAL、外键、忙等待，所有调用方都从这里取连接。"""

    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def _apply_v1(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
    stamp = now_iso()
    con.executemany(
        "INSERT OR IGNORE INTO category (name, color, sort_order, created_at) VALUES (?, ?, ?, ?)",
        [(name, color, order, stamp) for name, color, order in _SEED_CATEGORIES],
    )
    con.executemany(
        "INSERT OR IGNORE INTO term_map (wrong, right, is_regex, enabled, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(wrong, right, is_regex, enabled, stamp, stamp) for wrong, right, is_regex, enabled in _SEED_TERMS],
    )
    con.executemany(
        "INSERT OR IGNORE INTO app_setting (key, value, updated_at) VALUES (?, ?, ?)",
        [(key, value, stamp) for key, value in _default_settings().items()],
    )


_MIGRATIONS = {1: _apply_v1}


def _apply_v2(con: sqlite3.Connection) -> None:
    """v2：把 SenseVoice 实跑中新增的错听词补进术语表（全部拉丁词，按词边界替换）。

    来源是 2026-12-27 对 406.8 秒样片的实测输出：TOLKN / TOEN / TOKN / SKILLE /
    SKAILL / SCKAILL / ANO PICK / ANTOPIC / AENT。中文单字错听（兔、吐、托）误伤风险高，
    不自动加入，留待人工在设置页逐条添加。
    """

    stamp = now_iso()
    con.executemany(
        "INSERT OR IGNORE INTO term_map (wrong, right, is_regex, enabled, created_at, updated_at)"
        " VALUES (?, ?, 1, 1, ?, ?)",
        [(wrong, right, stamp, stamp) for wrong, right in _SEED_TERMS_V2],
    )


_MIGRATIONS = {1: _apply_v1, 2: _apply_v2}


def _apply_v3(con: sqlite3.Connection) -> None:
    """v3：补上「笔记 ↔ 标签」关联表。

    v1 只建了 tag，漏了关联表——标签挂不到笔记上。新建库时 schema.sql 已含该表，
    这里是给已经建过 v1/v2 的库补迁移。
    """

    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS note_tag (
          note_id TEXT NOT NULL REFERENCES note(id) ON DELETE CASCADE,
          tag_id  INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
          source  TEXT NOT NULL DEFAULT 'auto',
          PRIMARY KEY (note_id, tag_id)
        );
        CREATE INDEX IF NOT EXISTS idx_note_tag_tag ON note_tag (tag_id);
        """
    )


_MIGRATIONS = {1: _apply_v1, 2: _apply_v2, 3: _apply_v3}


def _apply_v4(con: sqlite3.Connection) -> None:
    """v4：把 note.aweme_id 的「全局唯一」放宽为「只对未删除行唯一」。

    原 DDL 写成列级 ``UNIQUE``，生成的是隐式索引，删不掉也改不了；
    软删之后就无法重新抓同一作品（IntegrityError: note.aweme_id）。
    这里重建 note 表换成部分唯一索引，孩子表的 FK 仍然指向 note。
    """

    con.executescript(
        """
        CREATE TABLE note_v4 (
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
        INSERT INTO note_v4 SELECT id, aweme_id, category_id, title, note_version, summary_first,
               summary_count, has_page_text, has_transcript, has_summary, degraded_reason,
               my_thoughts, created_by_task, deleted_at, created_at, updated_at
          FROM note;
        DROP TABLE note;
        ALTER TABLE note_v4 RENAME TO note;
        CREATE INDEX IF NOT EXISTS idx_note_cat  ON note (category_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_note_live ON note (deleted_at, created_at DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_note_aweme_live
          ON note (aweme_id) WHERE deleted_at IS NULL;
        """
    )


_MIGRATIONS = {1: _apply_v1, 2: _apply_v2, 3: _apply_v3, 4: _apply_v4}


def _apply_v5(con: sqlite3.Connection) -> None:
    """v5：task 加 source 列（web / cli），并把历史上的命令行任务按 id 前缀回填。

    ADD COLUMN 的默认值必须满足 CHECK，所以先给 'web'，再按 ``cli_`` 前缀改判；
    前缀只是识别依据，之后新写入的行一律显式带 source。
    """

    columns = {row[1] for row in con.execute("PRAGMA table_info(task)")}
    # 新库直接由 schema.sql 建表，已经带 source 列，这里只补老库
    if "source" not in columns:
        con.execute(
            "ALTER TABLE task ADD COLUMN source TEXT NOT NULL DEFAULT 'web'"
            " CHECK (source IN ('web','cli'))"
        )
    con.execute("UPDATE task SET source = 'cli' WHERE id LIKE 'cli\\_%' ESCAPE '\\'")
    con.execute("CREATE INDEX IF NOT EXISTS idx_task_source ON task (source, queued_at DESC)")


_MIGRATIONS = {1: _apply_v1, 2: _apply_v2, 3: _apply_v3, 4: _apply_v4, 5: _apply_v5}




def init_db(db_path: str | os.PathLike[str] | None = None) -> dict:
    """幂等建库：已是最新版本就直接返回，落后版本按序升级。"""

    path = resolve_db_path(db_path)
    try:
        con = connect(path)
        # 重建表型迁移（如 v4 换 note 的唯一约束）必须关外键，否则 DROP TABLE note
        # 会按 ON DELETE CASCADE 连锁删掉 note_material / note_tag / task.note_id。
        # PRAGMA 在事务内会被忽略，所以必须在 with con 之前单独执行。
        con.execute("PRAGMA foreign_keys = OFF")
        try:
            with con:
                current = con.execute("PRAGMA user_version").fetchone()[0]
                applied: list[int] = []
                for version in range(current + 1, SCHEMA_VERSION + 1):
                    step = _MIGRATIONS.get(version)
                    if step is None:
                        raise RuntimeError(f"缺少迁移脚本：v{version}")
                    step(con)
                    con.execute(f"PRAGMA user_version = {int(version)}")
                    applied.append(version)
        finally:
            con.execute("PRAGMA foreign_keys = ON")
        version_now = con.execute("PRAGMA user_version").fetchone()[0]
        con.close()
        return {
            "ok": True,
            "db_path": str(path),
            "from_version": current,
            "version": version_now,
            "applied": applied,
        }
    except Exception as exc:  # 建库失败要能一眼看出原因，不吞栈
        return {"ok": False, "db_path": str(path), "error_type": "db_error", "message": str(exc)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="建库/升级 douyin-notes 的 SQLite 数据库")
    parser.add_argument("--db", help="数据库路径，默认 data/app.db")
    parser.add_argument("--check", action="store_true", help="只检查当前版本，不执行迁移")
    args = parser.parse_args(argv)

    if args.check:
        path = resolve_db_path(args.db)
        if not path.exists():
            print(f"未建库：{path}")
            return 1
        con = connect(path)
        version = con.execute("PRAGMA user_version").fetchone()[0]
        con.close()
        print(f"{path} 版本={version} 目标={SCHEMA_VERSION}")
        return 0 if version == SCHEMA_VERSION else 1

    result = init_db(args.db)
    import json

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
