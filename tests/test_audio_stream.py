"""抓流契约测试：媒体拦截、音频挑选、ffmpeg 抽取、单次会话编排。

这些测试不依赖抖音网络：用假响应对象验证「服务器又改版时我们会怎么失败」，
用本地音频文件验证 ffmpeg 命令真的能只抽音频。
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from src.fetch.audio_stream import (
    MediaCollector,
    MediaHit,
    build_ffmpeg_cmd,
    classify_url,
    extract_audio,
    is_media_response,
    pick_audio_url,
)
from src.fetch.session import fetch_video_page_and_audio, load_cookies


FFMPEG = shutil.which("ffmpeg") or ""
SAMPLE_ID = "7693491362343226662"


class FakeResponse:
    def __init__(self, url: str, content_type: str, status: int = 200, length: int = 1024) -> None:
        self.url = url
        self.headers = {"content-type": content_type, "content-length": str(length)}
        self.status = status


class MediaResponseTests(unittest.TestCase):
    def test_only_media_content_types_are_collected(self):
        collector = MediaCollector()
        collector.on_response(FakeResponse("https://v.douyinvod.com/a/media-audio", "audio/mp4"))
        collector.on_response(FakeResponse("https://v.douyinvod.com/b/media-video", "video/mp4"))
        collector.on_response(FakeResponse("https://www.douyin.com/api/aweme", "application/json"))
        collector.on_response(FakeResponse("blob:https://www.douyin.com/x", "audio/mp4"))
        collector.on_response(FakeResponse("https://v.douyinvod.com/a/media-audio", "audio/mp4"))

        self.assertEqual(len(collector.hits), 2, "非媒体与重复地址都应被丢弃")
        self.assertTrue(all(hit.content_type for hit in collector.hits))

    def test_placeholder_segments_are_not_picked(self):
        collector = MediaCollector()
        collector.on_response(FakeResponse("https://v.douyinvod.com/uuu_placeholder.mp4", "video/mp4"))
        collector.on_response(FakeResponse("https://v.douyinvod.com/real/media-audio", "audio/mp4"))

        url, strategy = collector.pick()
        self.assertIn("media-audio", url)
        self.assertEqual(strategy, "media_audio")
        self.assertEqual(len(collector.hits), 2)
        self.assertEqual(len(collector.real_hits), 1)

    def test_broken_response_does_not_raise(self):
        class Exploding:
            @property
            def url(self):
                raise RuntimeError("boom")

        collector = MediaCollector()
        collector.on_response(Exploding())
        self.assertEqual(collector.hits, [])

    def test_content_type_round_trip_dicts_are_exported(self):
        collector = MediaCollector()
        collector.on_response(FakeResponse("https://v.douyinvod.com/a/media-audio", "audio/mp4", length=4096))
        summary = collector.summary()
        self.assertEqual(summary[0]["strategy"], "media_audio")
        self.assertEqual(summary[0]["content_length"], 4096)


class PickAudioUrlTests(unittest.TestCase):
    def test_priority_order(self):
        hits = [
            MediaHit("https://x/fallback.bin", "application/octet-stream"),
            MediaHit("https://x/media-video", "video/mp4"),
            MediaHit("https://x/audio-only", "audio/mp4"),
            MediaHit("https://x/media-audio", "audio/mp4"),
        ]
        self.assertEqual(pick_audio_url(hits)[1], "media_audio")
        self.assertEqual(pick_audio_url(hits[:3])[1], "audio_content_type")
        self.assertEqual(pick_audio_url(hits[:2])[1], "media_video")
        self.assertEqual(pick_audio_url([hits[0]])[1], "fallback")

    def test_empty_and_placeholder_only(self):
        self.assertEqual(pick_audio_url([]), ("", ""))
        only_placeholder = [MediaHit("https://x/uuu_1.mp4", "video/mp4")]
        self.assertEqual(pick_audio_url(only_placeholder), ("", ""))

    def test_classify_url(self):
        self.assertEqual(classify_url("https://x/media-audio"), "media_audio")
        self.assertEqual(classify_url("https://x/media-video"), "media_video")
        self.assertEqual(classify_url("https://x/y", "audio/mp4"), "audio_content_type")
        self.assertEqual(classify_url("https://x/y", "video/mp4"), "fallback")
        self.assertTrue(is_media_response("application/octet-stream"))
        self.assertFalse(is_media_response("text/html"))


class FfmpegCommandTests(unittest.TestCase):
    def test_command_only_takes_audio(self):
        cmd = build_ffmpeg_cmd("https://cdn/media-audio", "out.mp3", "ffmpeg")
        self.assertIn("-vn", cmd, "绝不允许下载视频轨")
        self.assertIn("libmp3lame", cmd)
        self.assertIn("https://cdn/media-audio", cmd)
        headers = cmd[cmd.index("-headers") + 1]
        self.assertIn("Referer: https://www.douyin.com/", headers)
        self.assertIn("User-Agent: Mozilla", headers)

    def test_cookie_header_is_optional(self):
        cmd = build_ffmpeg_cmd("https://cdn/a", "o.mp3", "ffmpeg", cookie_header="a=1; b=2")
        self.assertIn("Cookie: a=1; b=2", cmd[cmd.index("-headers") + 1])

    def test_local_source_gets_no_http_headers(self):
        cmd = build_ffmpeg_cmd("C:/tmp/tone.wav", "o.mp3", "ffmpeg")
        self.assertNotIn("-headers", cmd, "本地文件不能带 http 头，否则 ffmpeg 直接报错")
        self.assertIn("-vn", cmd)

    def test_overlong_cookie_header_is_dropped(self):
        # 67 个真实 cookie 拼起来会超过 ffmpeg 的 4KB 上限，实测报 overlong headers
        huge = "; ".join(f"cookie_{index}=" + "v" * 60 for index in range(80))
        self.assertGreater(len(huge), 4000)
        cmd = build_ffmpeg_cmd("https://cdn/a", "o.mp3", "ffmpeg", cookie_header=huge)
        headers = cmd[cmd.index("-headers") + 1]
        self.assertNotIn("Cookie:", headers)
        self.assertLess(len(headers.encode("utf-8")), 1000)


@unittest.skipUnless(FFMPEG, "本机没有 ffmpeg，跳过真实抽取")
class ExtractAudioTests(unittest.TestCase):
    def test_extracts_mp3_from_local_source(self):
        with TemporaryDirectory() as temp_dir:
            src = Path(temp_dir) / "tone.wav"
            make = subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=1", "-ac", "1", "-ar", "16000", "-y", str(src)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(make.returncode, 0, make.stderr)
            self.assertTrue(src.exists())

            out = Path(temp_dir) / "out.mp3"
            result = extract_audio(str(src), out, FFMPEG)

            self.assertTrue(result["ok"], result)
            self.assertGreater(out.stat().st_size, 0)
            self.assertGreater(result["bytes"], 0)

    def test_missing_source_is_structured_error(self):
        with TemporaryDirectory() as temp_dir:
            result = extract_audio("", Path(temp_dir) / "x.mp3", FFMPEG)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_type"], "invalid_input")

    def test_missing_ffmpeg_is_structured_error(self):
        result = extract_audio("https://cdn/a", "x.mp3", "definitely-not-ffmpeg")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "asr_error")


class CookieLoadingTests(unittest.TestCase):
    def test_reads_yaml_cookies(self):
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.yml"
            path.write_text("cookies:\n  sessionid: abc\n  ttwid: def\n", encoding="utf-8")
            cookies, error = load_cookies(path)
            self.assertEqual(error, "")
            self.assertEqual(cookies, {"sessionid": "abc", "ttwid": "def"})

    def test_reads_flat_json_cookies(self):
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cookies.json"
            path.write_text(json.dumps({"sessionid": "abc"}), encoding="utf-8")
            cookies, error = load_cookies(path)
            self.assertEqual((cookies, error), ({"sessionid": "abc"}, ""))

    def test_missing_file_and_empty_path(self):
        self.assertTrue(load_cookies("")[1])
        self.assertIn("不存在", load_cookies("C:/definitely/missing.yml")[1])


class SessionOrchestrationTests(unittest.TestCase):
    def test_single_browser_session_merges_metadata_page_text_and_audio(self):
        seen: dict[str, object] = {}

        def fake_fetch(aweme_id, **kwargs):
            seen["aweme_id"] = aweme_id
            seen["kwargs"] = kwargs
            collector = kwargs["media_collector"]
            collector.on_response(FakeResponse("https://cdn/media-audio", "audio/mp4", length=2048))
            return {
                "ok": True,
                "aweme_id": aweme_id,
                "title": "标题",
                "author": "作者",
                "source_url": f"https://www.douyin.com/video/{aweme_id}",
                "page_text": "页面文本",
            }

        with TemporaryDirectory() as temp_dir:
            with mock.patch("src.fetch.session.fetch_metadata_via_browser", side_effect=fake_fetch):
                with mock.patch(
                    "src.fetch.session.extract_audio",
                    return_value={"ok": True, "path": str(Path(temp_dir) / "a.mp3"),
                                  "bytes": 12345, "elapsed_ms": 900},
                ):
                    result = fetch_video_page_and_audio(
                        SAMPLE_ID, cookies={"sessionid": "abc"}, out_dir=temp_dir
                    )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["metadata"]["title"], "标题")
        self.assertEqual(result["page_text"], "页面文本")
        self.assertEqual(result["audio_strategy"], "media_audio")
        self.assertEqual(result["audio_bytes"], 12345)
        self.assertEqual(seen["aweme_id"], SAMPLE_ID)
        self.assertEqual(seen["kwargs"]["cookies"], {"sessionid": "abc"})
        self.assertIsNotNone(seen["kwargs"]["media_collector"])
        strategies = [probe["strategy"] for probe in result["probes"]]
        self.assertIn("media_audio", strategies)
        self.assertIn("ffmpeg", strategies)
        self.assertGreaterEqual(result["timings"]["browser_ms"], 0)

    def test_browser_failure_marks_task_failed_without_audio_probe(self):
        with mock.patch(
            "src.fetch.session.fetch_metadata_via_browser",
            return_value={"ok": False, "error_type": "browser_error", "message": "未登录"},
        ):
            result = fetch_video_page_and_audio(SAMPLE_ID, cookies={"a": "b"})

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "browser_error")
        self.assertEqual(result["probes"][0]["strategy"], "browser")
        self.assertFalse(result["probes"][0]["ok"])

    def test_no_audio_still_reports_page_success(self):
        def fake_fetch(aweme_id, **kwargs):
            return {
                "ok": True,
                "aweme_id": aweme_id,
                "title": "标题",
                "source_url": f"https://www.douyin.com/video/{aweme_id}",
                "page_text": "只有页面文本",
            }

        with mock.patch("src.fetch.session.fetch_metadata_via_browser", side_effect=fake_fetch):
            result = fetch_video_page_and_audio(SAMPLE_ID, cookies={})

        self.assertTrue(result["ok"])
        self.assertEqual(result["page_text"], "只有页面文本")
        self.assertEqual(result["audio_path"], "")
        self.assertEqual(result["audio_bytes"], None)
        failed = [probe for probe in result["probes"] if not probe["ok"]]
        self.assertTrue(failed, "没拦到音频流必须留下失败探针")


if __name__ == "__main__":
    unittest.main()
