"""设置 / 大模型配置 / 标签管理 / 修订回滚的接口测试。全部离线，不碰网络与模型。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from api import repo
from api.app import create_app
from api.render import note_to_markdown, parse_note_markdown

AWEME_ID = "7693491362343226662"


class AdminBase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)
        self.note_id = self._seed_note()

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def _seed_note(self) -> str:
        repo.upsert_aweme(
            self.con,
            {"aweme_id": AWEME_ID, "title": "标题", "author": "作者",
             "source_url": f"https://www.douyin.com/video/{AWEME_ID}", "desc": "#AI#Agent"},
        )
        return repo.insert_note(
            self.con, aweme_id=AWEME_ID, category_id=1, title="标题", note_version="v4.0",
            summary_points=["要点一", "要点二", "要点三", "要点四", "要点五"],
            page_text="页面文本", transcript="文字稿", transcript_raw="文字稿",
            asr_engine="engine", asr_model="model", asr_ms=1000, degraded_reason=None,
            task_id="t_seed", tags=["AI", "Agent"],
        )


class RevisionTests(AdminBase):
    def test_revision_detail_has_diff_against_current(self):
        self.client.patch(f"/api/notes/{self.note_id}", json={"my_thoughts": "旧想法"})
        self.client.patch(f"/api/notes/{self.note_id}", json={"my_thoughts": "新想法"})
        detail = self.client.get(f"/api/notes/{self.note_id}/revisions/1").get_json()["data"]
        self.assertIn("旧想法", detail["content_md"])
        self.assertIn("-旧想法", detail["diff"])
        self.assertIn("+新想法", detail["diff"])

    def test_restore_brings_back_old_thoughts_and_keeps_history(self):
        self.client.patch(f"/api/notes/{self.note_id}", json={"my_thoughts": "第一版"})
        self.client.patch(f"/api/notes/{self.note_id}", json={"my_thoughts": "第二版"})

        response = self.client.post(f"/api/notes/{self.note_id}/revisions/1/restore")
        self.assertEqual(response.status_code, 200)
        note = response.get_json()["data"]
        self.assertEqual(note["my_thoughts"], "第一版")

        revisions = self.client.get(f"/api/notes/{self.note_id}/revisions").get_json()["data"]
        self.assertEqual(revisions[0]["author"], "restore")
        self.assertEqual([item["rev_no"] for item in revisions], [3, 2, 1])

    def test_restore_missing_revision_is_400(self):
        response = self.client.post(f"/api/notes/{self.note_id}/revisions/99/restore")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "restore_failed")


class MarkdownRoundTripTests(unittest.TestCase):
    def test_parse_recovers_fields_written_by_note_to_markdown(self):
        note = {
            "id": "n_1", "title": "标题 #话题", "author": "作者", "source_url": "https://x",
            "aweme_id": "1", "category_name": "AI", "note_version": "v4.0",
            "created_at": "2026-12-27T10:00:00+08:00", "tags": ["AI", "Agent"],
            "my_thoughts": "我的思考",
            "material": {"page_text": "页面", "transcript": "文字稿",
                         "summary_points": ["第一点", "第二点"]},
        }
        parsed = parse_note_markdown(note_to_markdown(note))
        self.assertEqual(parsed["title"], "标题 #话题")
        self.assertEqual(parsed["tags"], ["AI", "Agent"])
        self.assertEqual(parsed["summary_points"], ["第一点", "第二点"])
        self.assertEqual(parsed["my_thoughts"], "我的思考")
        self.assertEqual(parsed["transcript"], "文字稿")


class SettingsTests(AdminBase):
    def test_editable_setting_is_written(self):
        response = self.client.patch("/api/settings", json={"transcript_prompt_limit": 4000})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["data"]["transcript_prompt_limit"], "4000")

    def test_unknown_setting_is_rejected(self):
        response = self.client.patch("/api/settings", json={"secret": "x"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "invalid_input")

    def test_nonexistent_path_is_rejected(self):
        response = self.client.patch("/api/settings", json={"cookies_path": "Z:\\nope\\config.yml"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("路径不存在", response.get_json()["error"]["message"])

    def test_keep_audio_accepts_booleanish(self):
        data = self.client.patch("/api/settings", json={"keep_audio": True}).get_json()["data"]
        self.assertEqual(data["keep_audio"], "1")
        data = self.client.patch("/api/settings", json={"keep_audio": False}).get_json()["data"]
        self.assertEqual(data["keep_audio"], "0")


class LlmProfileTests(AdminBase):
    def test_create_activate_and_mask_key(self):
        created = self.client.post(
            "/api/llm-profiles",
            json={"name": "DeepSeek", "model": "deepseek-chat", "api_key": "sk-1234567890abcd",
                  "base_url": "https://api.deepseek.com", "is_active": True},
        )
        self.assertEqual(created.status_code, 201)
        data = created.get_json()["data"]
        self.assertEqual(data["api_key_masked"], "sk-…abcd")
        self.assertNotIn("api_key", data, "接口不能回明文 key")

        other = self.client.post(
            "/api/llm-profiles",
            json={"name": "本地", "model": "qwen", "api_key": "k2"},
        ).get_json()["data"]
        activated = self.client.post(f"/api/llm-profiles/{other['id']}/activate")
        self.assertEqual(activated.status_code, 200)
        profiles = self.client.get("/api/llm-profiles").get_json()["data"]
        active = [item for item in profiles if item["is_active"] == 1]
        self.assertEqual([item["name"] for item in active], ["本地"])

    def test_patch_with_empty_key_keeps_old_key(self):
        created = self.client.post(
            "/api/llm-profiles",
            json={"name": "DeepSeek", "model": "deepseek-chat", "api_key": "sk-original"},
        ).get_json()["data"]
        self.client.patch(f"/api/llm-profiles/{created['id']}",
                          json={"model": "deepseek-reasoner", "api_key": ""})
        stored = repo.get_llm_profile(self.con, created["id"])
        self.assertEqual(stored["model"], "deepseek-reasoner")
        self.assertEqual(stored["api_key"], "sk-original")

    def test_test_endpoint_records_result(self):
        created = self.client.post(
            "/api/llm-profiles",
            json={"name": "fake", "model": "fake-model", "api_key": "k"},
        ).get_json()["data"]
        with patch("api.app.summarize_text", return_value=["ok"]):
            response = self.client.post(f"/api/llm-profiles/{created['id']}/test")
        body = response.get_json()["data"]
        self.assertTrue(body["ok"])
        stored = repo.get_llm_profile(self.con, created["id"])
        self.assertEqual(stored["is_active"], 0)
        row = self.con.execute("SELECT last_test_ok FROM llm_profile WHERE id = ?",
                              (created["id"],)).fetchone()
        self.assertEqual(row["last_test_ok"], 1)

    def test_failed_test_records_message(self):
        created = self.client.post(
            "/api/llm-profiles",
            json={"name": "fake", "model": "fake-model", "api_key": "k"},
        ).get_json()["data"]
        with patch("api.app.summarize_text", return_value={"ok": False, "message": "401 未授权"}):
            body = self.client.post(f"/api/llm-profiles/{created['id']}/test").get_json()["data"]
        self.assertFalse(body["ok"])
        self.assertIn("401", body["message"])

    def test_delete_profile(self):
        created = self.client.post(
            "/api/llm-profiles", json={"name": "tmp", "model": "m", "api_key": "k"}
        ).get_json()["data"]
        self.assertEqual(self.client.delete(f"/api/llm-profiles/{created['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/llm-profiles/{created['id']}").status_code, 404)


class TagTests(AdminBase):
    def _tag_id(self, name: str) -> int:
        row = self.con.execute("SELECT id FROM tag WHERE name = ?", (name,)).fetchone()
        return int(row["id"])

    def test_rename(self):
        response = self.client.patch(f"/api/tags/{self._tag_id('AI')}", json={"name": "人工智能"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["data"]["merged"])
        note = self.client.get(f"/api/notes/{self.note_id}").get_json()["data"]
        self.assertIn("人工智能", note["tags"])

    def test_rename_into_existing_name_merges(self):
        response = self.client.patch(f"/api/tags/{self._tag_id('Agent')}", json={"name": "AI"})
        self.assertTrue(response.get_json()["data"]["merged"])
        self.assertEqual(len(self.con.execute("SELECT * FROM tag").fetchall()), 1)
        note = self.client.get(f"/api/notes/{self.note_id}").get_json()["data"]
        self.assertEqual(note["tags"], ["AI"])

    def test_empty_name_is_rejected(self):
        response = self.client.patch(f"/api/tags/{self._tag_id('AI')}", json={"name": "   "})
        self.assertEqual(response.status_code, 400)

    def test_delete_tag_detaches_from_notes(self):
        response = self.client.delete(f"/api/tags/{self._tag_id('AI')}")
        self.assertEqual(response.status_code, 200)
        note = self.client.get(f"/api/notes/{self.note_id}").get_json()["data"]
        self.assertEqual(note["tags"], ["Agent"])
        self.assertEqual(self.client.delete("/api/tags/9999").status_code, 404)


if __name__ == "__main__":
    unittest.main()
