"""分类 CRUD 的接口测试。全部离线。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from api import repo
from api.app import create_app

AWEME_ID = "7693491362343226662"


class CategoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def cats(self):
        return self.client.get("/api/categories").json["data"]

    def test_create_and_list(self):
        resp = self.client.post("/api/categories", json={"name": "英语", "color": "#8a6b4a"})
        self.assertEqual(resp.status_code, 201, resp.json)
        new_id = resp.json["data"]["id"]
        item = [c for c in self.cats() if c["id"] == new_id][0]
        self.assertEqual(item["name"], "英语")
        self.assertEqual(item["color"], "#8a6b4a")
        self.assertEqual(item["count"], 0)
        self.assertGreaterEqual(item["sort_order"], 1)

    def test_create_rejects_blank_long_and_duplicate(self):
        self.assertEqual(self.client.post("/api/categories", json={"name": "  "}).status_code, 400)
        self.assertEqual(self.client.post("/api/categories", json={"name": "字" * 21}).status_code, 400)
        first = self.cats()[0]["name"]
        dup = self.client.post("/api/categories", json={"name": first})
        self.assertEqual(dup.status_code, 409)
        self.assertFalse(dup.json["ok"])

    def test_rename_and_conflict(self):
        created = self.client.post("/api/categories", json={"name": "面试"}).json["data"]["id"]
        ok = self.client.patch(f"/api/categories/{created}", json={"name": "面经"})
        self.assertEqual(ok.status_code, 200, ok.json)
        self.assertIn("面经", {c["name"] for c in self.cats()})

        other = [c for c in self.cats() if c["id"] != created][0]
        clash = self.client.patch(f"/api/categories/{created}", json={"name": other["name"]})
        self.assertEqual(clash.status_code, 409)
        self.assertEqual(
            self.client.patch("/api/categories/9999", json={"name": "x"}).status_code, 404
        )

    def test_update_color_and_sort(self):
        created = self.client.post("/api/categories", json={"name": "副业"}).json["data"]["id"]
        resp = self.client.patch(
            f"/api/categories/{created}", json={"color": "#5a6e8c", "sort_order": 1}
        )
        self.assertEqual(resp.status_code, 200)
        item = [c for c in self.cats() if c["id"] == created][0]
        self.assertEqual(item["color"], "#5a6e8c")
        self.assertEqual(item["sort_order"], 1)

    def test_delete_empty_then_guard_last_one(self):
        created = self.client.post("/api/categories", json={"name": "临时"}).json["data"]["id"]
        self.assertEqual(self.client.delete(f"/api/categories/{created}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/categories/{created}").status_code, 404)

        for cat in self.cats()[1:]:
            self.client.delete(f"/api/categories/{cat['id']}")
        last = self.cats()
        self.assertEqual(len(last), 1)
        self.assertEqual(self.client.delete(f"/api/categories/{last[0]['id']}").status_code, 409)

    def test_delete_blocked_when_notes_exist(self):
        target = self.cats()[0]
        repo.upsert_aweme(
            self.con,
            {
                "aweme_id": AWEME_ID,
                "title": "标题",
                "author": "作者",
                "source_url": f"https://www.douyin.com/video/{AWEME_ID}",
                "desc": "",
            },
        )
        repo.insert_note(
            self.con,
            aweme_id=AWEME_ID,
            category_id=target["id"],
            title="占位",
            note_version="v3.0",
            summary_points=[],
            page_text="页面文本",
            transcript="文字稿",
            transcript_raw="文字稿",
            asr_engine="engine",
            asr_model="model",
            asr_ms=1000,
            degraded_reason=None,
            task_id="t_cat",
            tags=[],
        )
        resp = self.client.delete(f"/api/categories/{target['id']}")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("1 篇", resp.json["error"]["message"])


if __name__ == "__main__":
    unittest.main()
