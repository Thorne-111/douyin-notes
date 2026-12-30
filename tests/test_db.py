"""数据层契约测试：建表、幂等、唯一约束、软删计数、外键。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from db.migrate import SCHEMA_VERSION, connect, init_db, now_iso


SAMPLE_ID = "7381234567890123456"


def _tables(con: sqlite3.Connection) -> set[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row[0] for row in rows}


class MigrateTests(unittest.TestCase):
    def test_creates_all_tables_and_records_version(self):
        with TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "data" / "app.db"
            result = init_db(db_path)

            self.assertTrue(result["ok"], result)
            self.assertEqual(result["version"], SCHEMA_VERSION)
            self.assertEqual(result["applied"], [1, 2, 3, 4, 5])
            self.assertTrue(db_path.exists())

            con = connect(db_path)
            try:
                self.assertEqual(
                    _tables(con),
                    {
                        "app_setting",
                        "aweme",
                        "category",
                        "fetch_probe",
                        "llm_profile",
                        "note",
                        "note_material",
                        "note_revision",
                        "note_tag",
                        "tag",
                        "task",
                        "task_event",
                        "term_map",
                    },
                )
                self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            finally:
                con.close()

    def test_init_is_idempotent_and_keeps_seed_rows_single(self):
        with TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "app.db"
            init_db(db_path)
            second = init_db(db_path)

            self.assertTrue(second["ok"], second)
            self.assertEqual(second["from_version"], SCHEMA_VERSION)
            self.assertEqual(second["applied"], [])

            con = connect(db_path)
            try:
                categories = [
                    row[0]
                    for row in con.execute("SELECT name FROM category ORDER BY sort_order")
                ]
                self.assertEqual(categories, ["AI", "编程", "理财"])
                self.assertEqual(con.execute("SELECT count(*) FROM term_map").fetchone()[0], 18)
                settings = {
                    row[0]: row[1] for row in con.execute("SELECT key, value FROM app_setting")
                }
                self.assertEqual(settings["keep_audio"], "0")
                self.assertEqual(settings["page_text_prompt_limit"], "8000")
                self.assertIn("cookies_path", settings)
            finally:
                con.close()

    def test_reports_paths_for_health_check(self):
        with TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "app.db"
            init_db(db_path)
            con = connect(db_path)
            try:
                rows = con.execute(
                    "SELECT key, value FROM app_setting"
                    " WHERE key IN ('cookies_path','asr_model_dir','vad_model_path','ffmpeg_path')"
                ).fetchall()
                self.assertEqual(len(rows), 4)
                for key, value in rows:
                    self.assertIsInstance(key, str)
                    self.assertIsInstance(value, str)
            finally:
                con.close()


class UpgradeTests(unittest.TestCase):
    def test_v1_database_upgrades_to_v2_without_losing_rows(self):
        with TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "app.db"
            init_db(db_path)

            # 模拟「只到 v1」的旧库：删掉 v2 补的规则并把版本号退回去
            con = connect(db_path)
            con.execute("PRAGMA user_version = 1")
            con.execute("DELETE FROM term_map WHERE wrong IN ('TOLKN','TOEN','TOKN','SKILLE','SKAILL','SCKAILL','ANO PICK','ANTOPIC','AENT')")
            con.commit()
            self.assertEqual(con.execute("SELECT count(*) FROM term_map").fetchone()[0], 9)
            con.close()

            result = init_db(db_path)
            self.assertEqual(result["from_version"], 1)
            self.assertEqual(result["applied"], [2, 3, 4, 5])

            con = connect(db_path)
            try:
                self.assertEqual(con.execute("SELECT count(*) FROM term_map").fetchone()[0], 18)
                self.assertEqual(con.execute("SELECT count(*) FROM category").fetchone()[0], 3)
            finally:
                con.close()


class ConstraintTests(unittest.TestCase):
    def _fresh(self, temp_dir: str) -> sqlite3.Connection:
        db_path = Path(temp_dir) / "app.db"
        init_db(db_path)
        return connect(db_path)

    def _insert_note(self, con: sqlite3.Connection, note_id: str, aweme_id: str) -> None:
        stamp = now_iso()
        con.execute(
            "INSERT OR IGNORE INTO aweme (aweme_id, title, source_url, created_at, updated_at)"
            " VALUES (?, '标题', 'https://www.douyin.com/video/1', ?, ?)",
            (aweme_id, stamp, stamp),
        )
        con.execute(
            "INSERT INTO note (id, aweme_id, category_id, title, note_version, created_at, updated_at)"
            " VALUES (?, ?, 1, '标题', 'v2.0', ?, ?)",
            (note_id, aweme_id, stamp, stamp),
        )

    def test_same_aweme_id_cannot_produce_two_notes(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                self._insert_note(con, "n_one", SAMPLE_ID)
                with self.assertRaises(sqlite3.IntegrityError):
                    self._insert_note(con, "n_two", SAMPLE_ID)
            finally:
                con.close()

    def test_soft_deleted_note_allows_refetching_same_video(self):
        """回归：v3 之前 note.aweme_id 是全局唯一，软删后再抓同一作品必炸 IntegrityError。"""

        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                self._insert_note(con, "n_one", SAMPLE_ID)
                con.execute("UPDATE note SET deleted_at = ? WHERE id = 'n_one'", (now_iso(),))
                con.commit()
                self._insert_note(con, "n_two", SAMPLE_ID)  # 不该抛异常
                live = con.execute(
                    "SELECT count(*) FROM note WHERE aweme_id = ? AND deleted_at IS NULL",
                    (SAMPLE_ID,),
                ).fetchone()[0]
                self.assertEqual(live, 1)
                with self.assertRaises(sqlite3.IntegrityError):
                    self._insert_note(con, "n_three", SAMPLE_ID)
            finally:
                con.close()

    def test_soft_deleted_note_leaves_category_count(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                self._insert_note(con, "n_one", SAMPLE_ID)
                count_sql = (
                    "SELECT count(*) FROM note WHERE category_id = ? AND deleted_at IS NULL"
                )
                self.assertEqual(con.execute(count_sql, (1,)).fetchone()[0], 1)

                con.execute("UPDATE note SET deleted_at = ? WHERE id = 'n_one'", (now_iso(),))
                con.commit()
                self.assertEqual(con.execute(count_sql, (1,)).fetchone()[0], 0)

                total = con.execute("SELECT count(*) FROM note").fetchone()[0]
                self.assertEqual(total, 1, "软删只隐藏，不物理删除")
            finally:
                con.close()

    def test_only_one_active_llm_profile(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                stamp = now_iso()
                con.execute(
                    "INSERT INTO llm_profile (name, model, api_key, is_active, created_at)"
                    " VALUES ('DeepSeek', 'deepseek-chat', 'k', 0, ?)",
                    (stamp,),
                )
                con.execute(
                    "INSERT INTO llm_profile (name, model, api_key, is_active, created_at)"
                    " VALUES ('本地', 'qwen', 'k', 1, ?)",
                    (stamp,),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(
                        "INSERT INTO llm_profile (name, model, api_key, is_active, created_at)"
                        " VALUES ('另一个', 'gpt', 'k', 1, ?)",
                        (stamp,),
                    )
            finally:
                con.close()

    def test_task_kind_and_stage_are_checked(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                stamp = now_iso()
                for bad_kind in ("bogus", "", "CREATE"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        con.execute(
                            "INSERT INTO task (id, kind, status, queued_at) VALUES (?, ?, 'queued', ?)",
                            (f"t_{bad_kind}", bad_kind, stamp),
                        )
                con.execute(
                    "INSERT INTO task (id, kind, status, stage, queued_at)"
                    " VALUES ('t_ok', 'create', 'running', 'transcript', ?)",
                    (stamp,),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute("UPDATE task SET stage = 'downloading' WHERE id = 't_ok'")
            finally:
                con.close()

    def test_foreign_keys_are_enforced(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                stamp = now_iso()
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(
                        "INSERT INTO note (id, aweme_id, category_id, title, note_version,"
                        " created_at, updated_at) VALUES ('n_x', ?, 999, '标题', 'v2.0', ?, ?)",
                        (SAMPLE_ID, stamp, stamp),
                    )
            finally:
                con.close()

    def test_category_name_must_be_single_and_non_empty(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                stamp = now_iso()
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(
                        "INSERT INTO category (name, created_at) VALUES ('   ', ?)", (stamp,)
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(
                        "INSERT INTO category (name, created_at) VALUES (?, ?)", ("AI", stamp)
                    )
            finally:
                con.close()

    def test_task_event_ids_are_monotonic_for_sse_replay(self):
        with TemporaryDirectory() as temp_dir:
            con = self._fresh(temp_dir)
            try:
                stamp = now_iso()
                con.execute(
                    "INSERT INTO task (id, kind, status, queued_at) VALUES ('t_1','create','running',?)",
                    (stamp,),
                )
                for message in ("开始", "抓元数据", "转写"):
                    con.execute(
                        "INSERT INTO task_event (task_id, type, stage, message, created_at)"
                        " VALUES ('t_1','stage','transcript',?,?)",
                        (message, stamp),
                    )
                ids = [row[0] for row in con.execute("SELECT id FROM task_event ORDER BY id")]
                self.assertEqual(ids, sorted(ids))
                self.assertEqual(len(set(ids)), 3)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
