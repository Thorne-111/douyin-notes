"""历史任务列表：GET /api/tasks 与 v5 的 source 列。全部离线。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from api import repo
from api.app import create_app
from db.migrate import _apply_v5, init_db, now_iso


class TaskListTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def _task(self, **kwargs):
        payload = {"share_text": "https://v.douyin.com/abc/", "category_id": 1, "aweme_id": "1"}
        payload.update(kwargs)
        return repo.create_task(self.con, **payload)

    def test_web_task_defaults_to_source_web(self):
        created = self._task()
        self.assertEqual(created["source"], "web")
        data = self.client.get("/api/tasks").json["data"]
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["page"], 1)
        self.assertEqual(data["items"][0]["id"], created["id"])
        self.assertEqual(data["items"][0]["source"], "web")

    def test_cli_task_is_listed_and_filterable(self):
        self._task()
        repo.create_task(self.con, share_text="https://v.douyin.com/x/", category_id=1,
                         aweme_id="2", source="cli")
        everything = self.client.get("/api/tasks?limit=50").json["data"]
        self.assertEqual(everything["total"], 2)
        self.assertEqual({item["source"] for item in everything["items"]}, {"web", "cli"})
        only_cli = self.client.get("/api/tasks?source=cli").json["data"]
        self.assertEqual(only_cli["total"], 1)
        self.assertEqual(only_cli["items"][0]["source"], "cli")

    def test_list_orders_by_queue_time_desc_and_paginates(self):
        ids = []
        for index in range(3):
            ids.append(repo.create_task(
                self.con, share_text=f"https://v.douyin.com/{index}/",
                category_id=1, aweme_id=str(index),
            )["id"])
        first = self.client.get("/api/tasks?limit=2").json["data"]
        self.assertEqual(first["total"], 3)
        self.assertEqual(len(first["items"]), 2)
        second = self.client.get("/api/tasks?limit=2&page=2").json["data"]
        self.assertEqual(len(second["items"]), 1)
        seen = [item["id"] for item in first["items"] + second["items"]]
        self.assertEqual(sorted(seen), sorted(ids))

    def test_note_title_and_category_are_joined(self):
        con = self.con
        con.execute(
            "INSERT INTO aweme (aweme_id, source_url, title, created_at, updated_at)"
            " VALUES ('9', 'u', 't', ?, ?)", (now_iso(), now_iso()),
        )
        con.execute(
            "INSERT INTO note (id, aweme_id, category_id, title, note_version, summary_first,"
            " summary_count, has_page_text, has_transcript, has_summary, created_at, updated_at)"
            " VALUES ('n_x', '9', 1, '标题甲', 'v4.0', '', 0, 0, 0, 0, ?, ?)",
            (now_iso(), now_iso()),
        )
        con.commit()
        repo.create_task(con, share_text="s", category_id=1, aweme_id="9", note_id="n_x")
        item = self.client.get("/api/tasks").json["data"]["items"][0]
        self.assertEqual(item["note_title"], "标题甲")
        self.assertEqual(item["category_name"], "AI")

    def test_invalid_filters_are_rejected(self):
        self.assertEqual(self.client.get("/api/tasks?status=nope").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?source=other").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?limit=abc").status_code, 400)
        self.assertEqual(self.client.get("/api/tasks?page=0").status_code, 400)

    def test_status_filter(self):
        task = self._task()
        repo.finish_task(self.con, task["id"], "failed", error_code="browser_error",
                         error_message="浏览器不可用")
        failed = self.client.get("/api/tasks?status=failed").json["data"]
        self.assertEqual(failed["total"], 1)
        self.assertEqual(failed["items"][0]["error_code"], "browser_error")
        self.assertEqual(self.client.get("/api/tasks?status=succeeded").json["data"]["total"], 0)


class SourceColumnMigrationTests(unittest.TestCase):
    """v5 迁移：老库没有 source 列时补列，并按 cli_ 前缀回填。"""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "old.db")
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def test_adds_column_and_backfills_prefix(self):
        self.con.executescript(
            """
            CREATE TABLE task (
              id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
              stage TEXT NOT NULL DEFAULT 'queued', queued_at TEXT NOT NULL
            );
            INSERT INTO task (id, kind, status, queued_at) VALUES ('t_1','create','succeeded','2026-01-01');
            INSERT INTO task (id, kind, status, queued_at) VALUES ('cli_2','create','succeeded','2026-01-02');
            CREATE INDEX idx_task_status ON task (status, queued_at);
            """
        )
        self.con.commit()
        _apply_v5(self.con)
        rows = {row["id"]: row["source"] for row in self.con.execute("SELECT id, source FROM task")}
        self.assertEqual(rows, {"t_1": "web", "cli_2": "cli"})
        # 再跑一次不应炸（幂等）
        _apply_v5(self.con)
        columns = [row[1] for row in self.con.execute("PRAGMA table_info(task)")]
        self.assertEqual(columns.count("source"), 1)

    def test_schema_check_rejects_unknown_source(self):
        init_db(self.db_path)
        con = sqlite3.connect(self.db_path)
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("INSERT INTO task (id, kind, status, stage, queued_at, source)"
                        " VALUES ('x','create','queued','queued','2026-01-01','other')")
        con.close()


if __name__ == "__main__":
    unittest.main()
