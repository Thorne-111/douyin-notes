"""CLI 链路测试：和 Web 共用 fetch/session + SenseVoice + SQLite，全部离线。"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from api import repo
from db.migrate import connect, init_db, now_iso
from scripts import run

AWEME_ID = "7381234567890123456"
VIDEO_URL = f"https://www.douyin.com/video/{AWEME_ID}"

POINTS = [f"要点 {index}" for index in range(1, 7)]


def _metadata() -> dict:
    return {
        "ok": True,
        "aweme_id": AWEME_ID,
        "title": "集成测试视频 #AI #Agent",
        "author": "测试作者",
        "source_url": VIDEO_URL,
        "desc": "视频描述。#AI",
        "tags": ["AI", "Agent", "大模型"],
    }


class CliBase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "app.db"
        init_db(str(self.db_path))
        self.export_dir = self.root / "export"
        self.audio = self.root / "audio.mp3"
        self.audio.write_bytes(b"fake")
        self.con = connect(str(self.db_path))
        self.addCleanup(self.con.close)
        # 空库里没有大模型配置，先插一套「激活」的，让要点链路可按默认跑通
        repo.upsert_llm_profile(
            self.con, name="fake", model="fake-llm", api_key="k-default",
            base_url="https://api.test", timeout_s=30, is_active=True,
        )

    def tearDown(self):
        pass

    def session(self, *, page_text="标题：集成测试视频\n\n描述：视频描述。", audio=True) -> dict:
        return {
            "ok": True,
            "aweme_id": AWEME_ID,
            "metadata": _metadata(),
            "page_text": page_text,
            "audio_url": "https://media.example.test/a.mp3" if audio else "",
            "audio_path": str(self.audio) if audio else "",
            "probes": [{"strategy": "ffmpeg", "ok": True, "note": "media_audio"}],
            "timings": {"browser_ms": 1000, "ffmpeg_ms": 200, "total_ms": 1200},
        }

    def run_cli(
        self,
        *,
        session=None,
        asr_text="这是音频转写出来的文字稿。",
        asr_ok=True,
        summary=None,
        **kwargs,
    ):
        engine = Mock()
        engine.transcribe.return_value = (
            {"ok": True, "text": asr_text, "segments": 3,
             "engine": "fake-asr", "model": "fake-model", "elapsed_ms": 120}
            if asr_ok
            else {"ok": False, "message": "boom"}
        )
        with (
            patch.object(run, "_setup_logging", return_value=Mock()),
            patch.object(run, "fetch_video_page_and_audio", return_value=session or self.session()),
            patch.object(run, "SenseVoiceEngine", return_value=engine),
            patch.object(run, "summarize_video_url", return_value=POINTS if summary is None else summary),
        ):
            result = run.process(
                VIDEO_URL,
                kwargs.pop("category", "AI"),
                db_path=self.db_path,
                export_dir=kwargs.pop("export_dir", self.export_dir),
                **kwargs,
            )
        return result, engine

    def notes(self):
        return self.client_notes()

    def client_notes(self):
        rows = self.con.execute(
            "SELECT id, title, note_version, degraded_reason, summary_count FROM note"
            " WHERE deleted_at IS NULL"
        ).fetchall()
        return [dict(row) for row in rows]

    def material(self, note_id):
        return dict(
            self.con.execute("SELECT * FROM note_material WHERE note_id = ?", (note_id,)).fetchone()
        )


class HappyPathTests(CliBase):
    def test_full_run_writes_db_and_exports_markdown(self):
        result, engine = self.run_cli()

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["note_version"], "v4.0")
        self.assertEqual(result["degraded"], [])
        self.assertEqual(result["summary_count"], 6)
        self.assertEqual(engine.transcribe.call_count, 1)

        notes = self.client_notes()
        self.assertEqual(len(notes), 1)
        note_id = notes[0]["id"]
        material = self.material(note_id)
        self.assertIn("文字稿", material["transcript"])
        self.assertIn("集成测试视频", material["page_text"])
        self.assertEqual(material["asr_engine"], "fake-asr")
        self.assertEqual(material["asr_model"], "fake-model")
        self.assertEqual(json.loads(material["summary_points"]), POINTS)

        tags = [r["name"] for r in self.con.execute(
            "SELECT t.name FROM note_tag nt JOIN tag t ON t.id = nt.tag_id WHERE nt.note_id = ?",
            (note_id,),
        )]
        self.assertIn("AI", tags)
        self.assertIn("Agent", tags)

        files = list(self.export_dir.glob("*.md"))
        self.assertEqual(len(files), 1)
        markdown = files[0].read_text(encoding="utf-8")
        self.assertIn("# 集成测试视频", markdown)
        self.assertIn("## 视频文字稿", markdown)
        self.assertIn("## AI 总结的核心要点", markdown)

    def test_run_is_recorded_as_finished_cli_task_with_probes(self):
        result, _ = self.run_cli()

        task = self.con.execute(
            "SELECT id, kind, status, stage, note_id, category_id, duration_ms, error_code"
            " FROM task WHERE id LIKE 'cli_%'"
        ).fetchone()
        self.assertIsNotNone(task, "命令行执行应写一条 task 行")
        self.assertEqual(task["status"], "succeeded")
        self.assertEqual(task["stage"], "done")
        self.assertEqual(task["note_id"], result["note_id"])
        self.assertIsNone(task["error_code"])
        self.assertGreaterEqual(task["duration_ms"], 0)

        note_task = self.con.execute(
            "SELECT created_by_task FROM note WHERE id = ?", (result["note_id"],)
        ).fetchone()
        self.assertEqual(note_task["created_by_task"], task["id"])

        probe_tasks = {
            row["task_id"] for row in self.con.execute("SELECT task_id FROM fetch_probe")
        }
        self.assertEqual(probe_tasks, {task["id"]}, "探针应挂在这次命令行任务上")

    def test_failed_fetch_is_recorded_as_failed_task(self):
        broken = {"ok": False, "error_type": "browser_error", "message": "浏览器不可用",
                  "probes": [{"strategy": "browser", "ok": False, "note": "失败"}],
                  "timings": {}}
        self.run_cli(session=broken)

        task = self.con.execute(
            "SELECT status, error_code, error_message FROM task WHERE id LIKE 'cli_%'"
        ).fetchone()
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error_code"], "browser_error")
        self.assertIn("浏览器不可用", task["error_message"])

    def test_audio_is_deleted_by_default_and_kept_on_request(self):
        self.run_cli()
        self.assertFalse(self.audio.exists())

        self.audio.write_bytes(b"fake")
        self.run_cli(keep_audio=True, category="编程")
        self.assertTrue(self.audio.exists())

    def test_summary_uses_active_llm_profile(self):
        self.con.execute(
            "UPDATE llm_profile SET api_key='k-test', base_url='https://api.test',"
            " model='m-test', is_active=1"
        )
        self.con.commit()
        with (
            patch.object(run, "_setup_logging", return_value=Mock()),
            patch.object(run, "fetch_video_page_and_audio", return_value=self.session()),
            patch.object(run, "SenseVoiceEngine", return_value=Mock(
                transcribe=Mock(return_value={"ok": True, "text": "文字稿", "segments": 1,
                                              "engine": "e", "model": "m", "elapsed_ms": 1})
            )),
            patch.object(run, "summarize_video_url", return_value=POINTS) as summarize,
        ):
            run.process(VIDEO_URL, "AI", db_path=self.db_path)

        kwargs = summarize.call_args.kwargs
        self.assertEqual(kwargs["api_key"], "k-test")
        self.assertEqual(kwargs["base_url"], "https://api.test")
        self.assertEqual(kwargs["model"], "m-test")


class DegradeTests(CliBase):
    def test_no_audio_degrades_transcript_and_keeps_v31(self):
        result, engine = self.run_cli(session=self.session(audio=False))

        self.assertTrue(result["ok"])
        self.assertEqual(result["note_version"], "v3.1")
        self.assertEqual(result["degraded"], ["transcript"])
        engine.transcribe.assert_not_called()
        self.assertEqual(self.client_notes()[0]["degraded_reason"], "transcript")

    def test_transcript_only_notes_are_v30(self):
        result, _ = self.run_cli(session=self.session(page_text=""))
        self.assertEqual(result["note_version"], "v3.0")
        self.assertEqual(result["degraded"], ["page_text"])

    def test_asr_failure_retries_once_then_marks_degraded(self):
        _, engine = self.run_cli(asr_ok=False)
        self.assertEqual(engine.transcribe.call_count, 2)
        self.assertEqual(self.client_notes()[0]["note_version"], "v3.1")
        self.assertIn("transcript", self.client_notes()[0]["degraded_reason"])

    def test_no_asr_flag_skips_engine(self):
        result, engine = self.run_cli(no_asr=True)
        engine.transcribe.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertIn("transcript", result["degraded"])

    def test_summary_failure_still_writes_note(self):
        result, _ = self.run_cli(summary={"ok": False, "message": "额度用尽"})
        self.assertTrue(result["ok"])
        self.assertIn("summary", result["degraded"])
        self.assertEqual(self.client_notes()[0]["note_version"], "v3.1")

    def test_fetch_failure_returns_error_and_writes_nothing(self):
        broken = {"ok": False, "error_type": "browser_error", "message": "浏览器不可用",
                  "probes": [{"strategy": "browser", "ok": False, "note": "失败"}],
                  "timings": {}}
        result, engine = self.run_cli(session=broken)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "browser_error")
        engine.transcribe.assert_not_called()
        self.assertEqual(self.client_notes(), [])


class GuardTests(CliBase):
    def test_invalid_link(self):
        result = run.process("这不是链接", "AI", db_path=self.db_path)
        self.assertEqual(result["error_type"], "invalid_url")

    def test_duplicate_short_circuits_before_fetch(self):
        self.run_cli()
        with patch.object(run, "fetch_video_page_and_audio") as fetch:
            result = run.process(VIDEO_URL, "AI", db_path=self.db_path)
        self.assertTrue(result["duplicate"])
        fetch.assert_not_called()

    def test_busy_when_web_task_running(self):
        self.con.execute(
            "INSERT INTO task (id, kind, share_text, category_id, status, stage, queued_at)"
            " VALUES ('t_busy','create','',1,'running','fetch_meta',?)",
            (now_iso(),),
        )
        self.con.commit()
        with patch.object(run, "fetch_video_page_and_audio") as fetch:
            result = run.process(VIDEO_URL, "AI", db_path=self.db_path)
        self.assertEqual(result["error_type"], "busy")
        fetch.assert_not_called()

    def test_unknown_category_is_created(self):
        result, _ = self.run_cli(category="冒烟分类")
        self.assertTrue(result["ok"])
        row = self.con.execute("SELECT id FROM category WHERE name = '冒烟分类'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(result["category"], "冒烟分类")

    def test_category_name_too_long_is_rejected(self):
        result, _ = self.run_cli(category="字" * 21)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "invalid_input")

    def test_default_category_when_omitted(self):
        result, _ = self.run_cli(category=None)
        self.assertTrue(result["ok"])
        first = self.con.execute("SELECT name FROM category ORDER BY sort_order, name LIMIT 1").fetchone()
        self.assertEqual(result["category"], first["name"])


class LegacyShapeTests(CliBase):
    def test_old_external_script_hooks_are_gone(self):
        for name in ("transcribe_video", "NOTES_ROOT", "COOKIES_PATH", "refresh_catalog"):
            self.assertFalse(hasattr(run, name), name)


if __name__ == "__main__":
    unittest.main()
