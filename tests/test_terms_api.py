"""术语替换表：增删改、预览、一键回刷历史文字稿。

全部离线，不需要模型也不需要网络。
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from api import repo
from api.app import create_app

AWEME_ID = "7693491362343226662"
RAW = "第一句 TOKEN 和 TOLKEN 还有 PROMPT 与 PROMT，词边界不能被 tokenizer 误伤。"


class TermBase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)
        repo.upsert_aweme(self.con, {"aweme_id": AWEME_ID, "title": "标题"})
        self.note_id = repo.insert_note(
            self.con, aweme_id=AWEME_ID, category_id=1, title="标题", note_version="v3.0",
            summary_points=[], page_text="", transcript=RAW, transcript_raw=RAW,
            asr_engine="e", asr_model="m", asr_ms=1, degraded_reason=None,
            task_id="t1", tags=[],
        )

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()


class TermCrudTests(TermBase):
    def test_list_returns_seeded_rules_with_hits(self):
        rows = self.client.get("/api/terms").get_json()["data"]
        self.assertGreaterEqual(len(rows), 18)
        self.assertIn("hit_count", rows[0])

    def test_create_and_reject_duplicate(self):
        created = self.client.post("/api/terms", json={"wrong": "SCAIL", "right": "Skill"})
        self.assertEqual(created.status_code, 201)
        again = self.client.post("/api/terms", json={"wrong": "SCAIL", "right": "Skill"})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.get_json()["error"]["code"], "conflict")

    def test_empty_or_identical_is_rejected(self):
        self.assertEqual(self.client.post("/api/terms", json={"wrong": "", "right": "X"}).status_code, 400)
        self.assertEqual(
            self.client.post("/api/terms", json={"wrong": "ABC", "right": "ABC"}).status_code, 400
        )

    def test_toggle_enabled_and_delete(self):
        created = self.client.post("/api/terms", json={"wrong": "SCAIL", "right": "Skill"}).get_json()["data"]
        patched = self.client.patch(f"/api/terms/{created['id']}", json={"enabled": False}).get_json()["data"]
        self.assertEqual(patched["enabled"], 0)
        self.assertEqual(self.client.delete(f"/api/terms/{created['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/terms/{created['id']}").status_code, 404)


class TermPreviewTests(TermBase):
    def test_preview_does_not_touch_db(self):
        response = self.client.post("/api/terms/preview", json={"text": RAW})
        data = response.get_json()["data"]
        self.assertTrue(data["changed"])
        self.assertIn("Token", data["after"])
        self.assertIn("Prompt", data["after"])
        self.assertIn("tokenizer", data["after"], "词边界规则不能把 tokenizer 改掉")
        self.assertNotIn("TOLKEN", data["after"])
        note = repo.get_note(self.con, self.note_id)
        self.assertEqual(note["material"]["transcript"], RAW, "预览不能落库")

    def test_empty_text_is_rejected(self):
        self.assertEqual(self.client.post("/api/terms/preview", json={"text": " "}).status_code, 400)


class ReplayTests(TermBase):
    def test_replay_single_note_rewrites_and_keeps_revision(self):
        response = self.client.post("/api/terms/replay", json={"note_id": self.note_id})
        data = response.get_json()["data"]
        self.assertEqual(data["changed"], 1)
        self.assertGreater(data["hits"].get("TOLKEN", 0), 0)
        note = repo.get_note(self.con, self.note_id)
        self.assertNotIn("TOLKEN", note["material"]["transcript"])
        self.assertIn("tokenizer", note["material"]["transcript"])
        revisions = repo.list_revisions(self.con, self.note_id)
        self.assertEqual(revisions[0]["author"], "replay-terms")
        self.assertIn("transcript", revisions[0]["changed_fields"])

    def test_replay_is_idempotent(self):
        self.client.post("/api/terms/replay", json={"note_id": self.note_id})
        second = self.client.post("/api/terms/replay", json={"note_id": self.note_id}).get_json()["data"]
        self.assertEqual(second["changed"], 0, "已经刷过一遍就不该再造修订")

    def test_dry_run_reports_but_does_not_write(self):
        data = self.client.post(
            "/api/terms/replay", json={"note_id": self.note_id, "dry_run": True}
        ).get_json()["data"]
        self.assertEqual(data["changed"], 1)
        note = repo.get_note(self.con, self.note_id)
        self.assertEqual(note["material"]["transcript"], RAW)

    def test_disabled_rule_is_not_applied(self):
        rows = {row["wrong"]: row for row in self.client.get("/api/terms").get_json()["data"]}
        self.client.patch(f"/api/terms/{rows['TOLKEN']['id']}", json={"enabled": False})
        data = self.client.post("/api/terms/replay", json={"note_id": self.note_id}).get_json()["data"]
        note = repo.get_note(self.con, self.note_id)
        self.assertIn("TOLKEN", note["material"]["transcript"], "关掉的规则不该再替换")
        self.assertNotIn("TOLKEN", data["hits"])

    def test_replay_unknown_note_is_404(self):
        self.assertEqual(self.client.post("/api/terms/replay", json={"note_id": "n_x"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
