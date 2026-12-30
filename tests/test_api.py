"""API 契约测试：信封、判重、笔记读写、SSE 重放。不碰网络，不起任务执行器。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from api import repo
from api.app import create_app

AWEME_ID = "7693491362343226662"
SHARE = f"3.14 复制打开抖音，看看【某作者的作品】标题 https://www.douyin.com/video/{AWEME_ID}"


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def _seed_note(self, aweme_id: str = AWEME_ID, category_id: int = 1) -> str:
        repo.upsert_aweme(
            self.con,
            {"aweme_id": aweme_id, "title": "标题", "author": "作者",
             "source_url": f"https://www.douyin.com/video/{aweme_id}", "desc": "描述 #AI#Agent"},
        )
        return repo.insert_note(
            self.con,
            aweme_id=aweme_id,
            category_id=category_id,
            title="标题",
            note_version="v4.0",
            summary_points=["要点一", "要点二", "要点三", "要点四", "要点五"],
            page_text="页面文本",
            transcript="文字稿第一段\n文字稿第二段",
            transcript_raw="文字稿第一段\n文字稿第二段",
            asr_engine="sherpa-onnx SenseVoice int8 / cpu",
            asr_model="sensevoice",
            asr_ms=11500,
            degraded_reason=None,
            task_id="t_seed",
            tags=["AI", "Agent"],
        )


class TaskApiTests(ApiTestCase):
    def test_empty_share_text_is_rejected(self):
        response = self.client.post("/api/tasks", json={"share_text": "  "})
        self.assertEqual(response.status_code, 400)
        body = response.get_json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], "invalid_input")

    def test_unparsable_link_is_rejected(self):
        response = self.client.post("/api/tasks", json={"share_text": "没有链接的一段话"})
        self.assertEqual(response.status_code, 400)
        self.assertIn(response.get_json()["error"]["code"], {"invalid_url", "invalid_aweme_id"})

    def test_submit_creates_queued_task_with_default_category(self):
        response = self.client.post("/api/tasks", json={"share_text": SHARE})
        self.assertEqual(response.status_code, 201)
        data = response.get_json()["data"]
        self.assertEqual(data["aweme_id"], AWEME_ID)
        self.assertEqual(data["status"], "queued")

        task = self.client.get(f"/api/tasks/{data['task_id']}").get_json()["data"]
        self.assertEqual(task["category_id"], 1)
        self.assertEqual(task["events"], [])

    def test_second_submit_of_same_video_is_duplicate(self):
        first = self.client.post("/api/tasks", json={"share_text": SHARE})
        self.assertEqual(first.status_code, 201)
        second = self.client.post("/api/tasks", json={"share_text": SHARE})
        self.assertEqual(second.status_code, 409)
        error = second.get_json()["error"]
        self.assertEqual(error["code"], "DUPLICATE")
        self.assertIn("task_id", error["detail"])

    def test_existing_note_blocks_new_task(self):
        note_id = self._seed_note()
        response = self.client.post("/api/tasks", json={"share_text": SHARE})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["error"]["detail"]["note_id"], note_id)

    def test_unknown_task_is_404(self):
        response = self.client.get("/api/tasks/t_missing")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"]["code"], "not_found")

    def test_sse_replays_events_then_closes(self):
        task = self.client.post("/api/tasks", json={"share_text": SHARE}).get_json()["data"]
        repo.add_event(self.con, task["task_id"], "stage", stage="fetch_meta", message="抓元数据")
        repo.add_event(self.con, task["task_id"], "done", stage="done", message="完成",
                       payload={"note_id": "n_x"})
        repo.finish_task(self.con, task["task_id"], "succeeded", note_id=None)

        response = self.client.get(f"/api/tasks/{task['task_id']}/events")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/event-stream")
        body = response.get_data(as_text=True)
        self.assertIn("event: stage", body)
        self.assertIn("event: done", body)
        self.assertIn('"note_id": "n_x"', body)


class NoteApiTests(ApiTestCase):
    def test_empty_library_returns_facets(self):
        body = self.client.get("/api/notes").get_json()["data"]
        self.assertEqual(body["items"], [])
        self.assertEqual(body["total"], 0)
        self.assertEqual(len(body["facets"]["categories"]), 3)

    def test_note_detail_contains_material_and_tags(self):
        note_id = self._seed_note()
        note = self.client.get(f"/api/notes/{note_id}").get_json()["data"]
        self.assertEqual(note["note_version"], "v4.0")
        self.assertEqual(note["material"]["transcript"], "文字稿第一段\n文字稿第二段")
        self.assertEqual(len(note["material"]["summary_points"]), 5)
        self.assertEqual(note["tags"], ["AI", "Agent"])

    def test_missing_note_is_404(self):
        self.assertEqual(self.client.get("/api/notes/n_missing").status_code, 404)

    def test_patch_updates_thoughts_and_category(self):
        note_id = self._seed_note()
        response = self.client.patch(
            f"/api/notes/{note_id}",
            json={"my_thoughts": "我的复盘", "category_id": 2, "tags": ["编程"]},
        )
        self.assertEqual(response.status_code, 200)
        note = response.get_json()["data"]
        self.assertEqual(note["my_thoughts"], "我的复盘")
        self.assertEqual(note["category_name"], "编程")
        self.assertEqual(note["tags"], ["编程"])

    def test_category_counts_follow_notes(self):
        self._seed_note()
        categories = self.client.get("/api/categories").get_json()["data"]
        counts = {item["name"]: item["count"] for item in categories}
        self.assertEqual(counts["AI"], 1)
        self.assertEqual(counts["编程"], 0)

    def test_search_matches_transcript(self):
        self._seed_note()
        found = self.client.get("/api/notes?q=第二段").get_json()["data"]
        self.assertEqual(found["total"], 1)
        missing = self.client.get("/api/notes?q=不存在的词").get_json()["data"]
        self.assertEqual(missing["total"], 0)

    def test_export_markdown_contains_sections(self):
        note_id = self._seed_note()
        response = self.client.get(f"/api/notes/{note_id}/export.md")
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        for section in ("## 页面文本", "## 视频文字稿", "## AI 总结的核心要点"):
            self.assertIn(section, text)
        self.assertIn("1. 要点一", text)

    def test_patch_records_revision_only_when_something_changed(self):
        note_id = self._seed_note()
        self.client.patch(f"/api/notes/{note_id}", json={"my_thoughts": "第一版想法"})
        revisions = self.client.get(f"/api/notes/{note_id}/revisions").get_json()["data"]
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["author"], "user")
        self.assertIn("my_thoughts", revisions[0]["changed_fields"])

        # 同样的内容再存一次不应该造出空修订
        self.client.patch(f"/api/notes/{note_id}", json={"my_thoughts": "第一版想法"})
        revisions = self.client.get(f"/api/notes/{note_id}/revisions").get_json()["data"]
        self.assertEqual(len(revisions), 1)

        self.client.patch(f"/api/notes/{note_id}", json={"my_thoughts": "改过的想法"})
        revisions = self.client.get(f"/api/notes/{note_id}/revisions").get_json()["data"]
        self.assertEqual([item["rev_no"] for item in revisions], [2, 1])
        self.assertGreater(revisions[0]["md_chars"], 0)

    def test_revisions_of_missing_note_is_404(self):
        self.assertEqual(self.client.get("/api/notes/n_missing/revisions").status_code, 404)

    def test_library_zip_holds_index_and_one_file_per_note(self):
        import io
        import zipfile

        self._seed_note()
        response = self.client.get("/api/export.zip")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        self.assertEqual(response.headers["X-Note-Count"], "1")
        with zipfile.ZipFile(io.BytesIO(response.get_data())) as bundle:
            names = bundle.namelist()
            self.assertIn("INDEX.md", names)
            note_files = [name for name in names if name.startswith("notes/AI/")]
            self.assertEqual(len(note_files), 1)
            body = bundle.read(note_files[0]).decode("utf-8")
            self.assertIn("## AI 总结的核心要点", body)
            index = bundle.read("INDEX.md").decode("utf-8")
            self.assertIn("共 1 篇", index)
            from urllib.parse import quote

            self.assertIn(quote(note_files[0]), index, "索引里的链接必须指向 zip 内真实路径")

    def test_soft_deleted_note_stays_out_of_zip(self):
        import io
        import zipfile

        note_id = self._seed_note()
        self.con.execute("UPDATE note SET deleted_at = ? WHERE id = ?", ("2026-12-27T00:00:00+08:00", note_id))
        self.con.commit()
        response = self.client.get("/api/export.zip")
        with zipfile.ZipFile(io.BytesIO(response.get_data())) as bundle:
            self.assertEqual([name for name in bundle.namelist() if name.startswith("notes/")], [])
            self.assertIn("共 0 篇", bundle.read("INDEX.md").decode("utf-8"))


class ResummarizeTests(ApiTestCase):
    def test_resummarize_without_llm_is_rejected(self):
        note_id = self._seed_note()
        response = self.client.post(f"/api/notes/{note_id}/resummarize")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "llm_not_configured")

    def test_resummarize_without_material_is_rejected(self):
        note_id = self._seed_note(aweme_id="7693491362343226663")
        self.con.execute(
            "UPDATE note_material SET page_text = '', transcript = '' WHERE note_id = ?", (note_id,)
        )
        repo.upsert_llm_profile(self.con, name="fake", model="fake-model", api_key="k")
        self.con.commit()
        response = self.client.post(f"/api/notes/{note_id}/resummarize")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "no_material")

    def test_resummarize_queues_task_and_writes_revision(self):
        from api.runner import TaskRunner
        from unittest.mock import patch

        note_id = self._seed_note()
        repo.upsert_llm_profile(self.con, name="fake", model="fake-model", api_key="k")
        self.con.commit()

        response = self.client.post(f"/api/notes/{note_id}/resummarize")
        self.assertEqual(response.status_code, 201)
        task_id = response.get_json()["data"]["task_id"]

        points = ["新要点一", "新要点二", "新要点三", "新要点四", "新要点五"]
        runner = TaskRunner(self.db_path)
        con = repo.get_connection(self.db_path)
        try:
            with patch("api.runner.summarize_video_url", return_value=points):
                task = repo.claim_next_task(con)
                runner._run_task(con, task)
            finished = repo.get_task(con, task_id)
            self.assertEqual(finished["status"], "succeeded")
            note = repo.get_note(con, note_id)
            self.assertEqual(note["material"]["summary_points"], points)
            self.assertEqual(note["note_version"], "v4.0")
            self.assertIsNone(note["degraded_reason"])
            revisions = repo.list_revisions(con, note_id)
            self.assertEqual(revisions[0]["author"], "resummarize")
        finally:
            con.close()

    def test_second_resummarize_while_pending_is_duplicate(self):
        note_id = self._seed_note()
        repo.upsert_llm_profile(self.con, name="fake", model="fake-model", api_key="k")
        self.con.commit()
        first = self.client.post(f"/api/notes/{note_id}/resummarize")
        self.assertEqual(first.status_code, 201)
        second = self.client.post(f"/api/notes/{note_id}/resummarize")
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.get_json()["error"]["code"], "DUPLICATE")


class HealthTests(ApiTestCase):
    def test_health_reports_components(self):
        data = self.client.get("/api/health").get_json()["data"]
        self.assertEqual(data["app"]["schema_version"], 5)
        for key in ("ffmpeg", "cookies", "asr", "llm", "queue"):
            self.assertIn(key, data)
        self.assertFalse(data["llm"]["configured"])

    def test_settings_expose_existence_flags(self):
        data = self.client.get("/api/settings").get_json()["data"]
        self.assertIn("cookies_path_exists", data)
        self.assertIn("asr_model_dir_exists", data)


class RunnerUnitTests(ApiTestCase):
    def test_tag_collection_prefers_hashtags(self):
        from api.runner import collect_tags, note_version_for

        tags = collect_tags({"desc": "讲讲 #大模型# 和 #Agent#", "title": "#RAG# 入门", "tags": ["AI"]})
        self.assertEqual(tags, ["AI", "大模型", "Agent", "RAG"])
        self.assertEqual(note_version_for(page_text="p", transcript="t", summary=["a"]), "v4.0")
        self.assertEqual(note_version_for(page_text="p", transcript="t", summary=[]), "v3.1")
        self.assertEqual(note_version_for(page_text="p", transcript="", summary=[]), "v3.1")
        self.assertEqual(note_version_for(page_text="", transcript="t", summary=[]), "v3.0")
        self.assertEqual(note_version_for(page_text="", transcript="", summary=[]), "v2.0")


if __name__ == "__main__":
    unittest.main()
