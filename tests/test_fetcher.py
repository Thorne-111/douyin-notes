import json
from unittest.mock import patch
import unittest
from urllib.parse import quote

from src.fetcher import (
    _candidate_metadata,
    fetch_aweme_metadata,
    parse_metadata_from_html,
)
from src.http_client import requests as http_requests


SAMPLE_ID = "7381234567890123456"


class _FakeResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        return None


class FetcherTests(unittest.TestCase):
    def _fixture_html(self):
        description = (
            "Python 异步编程入门。\n"
            "从事件循环开始理解并发执行。#Python# #异步编程#"
        )
        payload = {
            "__DEFAULT_SCOPE__": {
                "webapp.video-detail": {
                    "aweme": {
                        "recommendations": [
                            {"aweme_id": "7399999999999999999", "desc": "错误作品", "author": {"nickname": "噪声"}}
                        ],
                        "detail": {
                            "aweme_id": SAMPLE_ID,
                            "title": "Python 异步编程入门",
                            "desc": description,
                            "author": {"nickname": "示例作者"},
                            "create_time": 1704067200,
                            "digg_count": 128,
                            "comment_count": "36",
                            "collect_count": 9,
                            "share_count": 0,
                            "video": {
                                "play_addr": {
                                    "url_list": ["https://media.example.test/video.mp4"]
                                }
                            },
                        },
                    }
                }
            }
        }
        encoded = json.dumps(payload, ensure_ascii=False)
        return (
            "<html><script id='__UNIVERSAL_DATA_FOR_REHYDRATION__' "
            f"type='application/json'>{encoded}</script></html>"
        )

    def test_fetches_and_parses_target_aweme_from_embedded_json(self):
        response = _FakeResponse(self._fixture_html())
        with patch("src.fetcher.requests.get", return_value=response) as get:
            result = fetch_aweme_metadata(SAMPLE_ID, timeout=3.5)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "Python 异步编程入门")
        self.assertEqual(result["author"], "示例作者")
        self.assertEqual(
            result["desc"],
            "Python 异步编程入门。\n从事件循环开始理解并发执行。#Python# #异步编程#",
        )
        self.assertEqual(result["create_time"], "2024-01-01")
        self.assertEqual(result["digg_count"], "128")
        self.assertEqual(result["comment_count"], "36")
        self.assertEqual(result["collect_count"], "9")
        self.assertEqual(result["share_count"], "0")
        self.assertEqual(result["tags"], "#Python #异步编程")
        self.assertEqual(result["video_url"], "https://media.example.test/video.mp4")
        self.assertEqual(result["aweme_id"], SAMPLE_ID)
        self.assertEqual(result["source_url"], f"https://www.douyin.com/video/{SAMPLE_ID}")
        call = get.call_args
        self.assertEqual(call.args[0], result["source_url"])
        self.assertEqual(call.kwargs["timeout"], 3.5)
        self.assertIn("Mozilla/5.0", call.kwargs["headers"]["User-Agent"])

    def test_reads_url_encoded_render_data(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "desc": "本地 fixture 标题",
                "author_info": {"nickname": "本地作者"},
            }
        }
        page = (
            "<script id='RENDER_DATA' type='application/json'>"
            + quote(json.dumps(payload, ensure_ascii=False))
            + "</script>"
        )
        result = parse_metadata_from_html(page, SAMPLE_ID)
        self.assertTrue(result["ok"])
        self.assertEqual(result["author"], "本地作者")
        self.assertEqual(result["create_time"], "")
        self.assertEqual(result["digg_count"], "")
        self.assertEqual(result["comment_count"], "")
        self.assertEqual(result["collect_count"], "")
        self.assertEqual(result["share_count"], "")
        self.assertEqual(result["tags"], "")

    def test_candidate_extracts_optional_note_fields_without_crashing(self):
        node = {
            "aweme_id": SAMPLE_ID,
            "title": "标题带话题 #标题话题#",
            "desc": "完整描述第一句。\n完整描述第二句。#Python# #编程#",
            "author": {"nickname": "字段作者"},
            "create_time": 1704067200000,
            "digg_count": 0,
            "comment_count": "12",
            "collect_count": None,
            "share_count": {"unexpected": "shape"},
        }

        metadata = _candidate_metadata(node, SAMPLE_ID)

        self.assertIsNotNone(metadata)
        self.assertEqual(metadata["title"], "标题带话题 #标题话题#")
        self.assertEqual(metadata["desc"], node["desc"])
        self.assertEqual(metadata["create_time"], "2024-01-01")
        self.assertEqual(metadata["digg_count"], "0")
        self.assertEqual(metadata["comment_count"], "12")
        self.assertEqual(metadata["collect_count"], "")
        self.assertEqual(metadata["share_count"], "")
        self.assertEqual(metadata["tags"], "#Python #编程 #标题话题")

    def test_missing_author_is_returned_with_explicit_failure_marker(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "无作者标题",
                "desc": "描述仍然可用。",
                "author": {"nickname": "  "},
            }
        }
        page = (
            "<script id='__UNIVERSAL_DATA_FOR_REHYDRATION__' type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )

        result = parse_metadata_from_html(page, SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["author"], "作者信息抓取失败")
        self.assertEqual(result["desc"], "描述仍然可用。")

    def test_prefers_complete_author_over_incomplete_candidate(self):
        payload = {
            "fallback": {
                "aweme_id": SAMPLE_ID,
                "title": "候选标题",
                "desc": "候选描述",
            },
            "detail": {
                "aweme_id": SAMPLE_ID,
                "title": "完整标题",
                "desc": "完整描述",
                "author": {"nickname": "完整作者"},
            },
        }
        page = (
            "<script type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )

        result = parse_metadata_from_html(page, SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["author"], "完整作者")
        self.assertEqual(result["title"], "完整标题")

    def test_prefers_target_candidate_with_playable_video_url(self):
        payload = {
            "first": {
                "aweme_id": SAMPLE_ID,
                "title": "仅元数据",
                "author": {"nickname": "作者"},
            },
            "second": {
                "aweme_id": SAMPLE_ID,
                "title": "含视频地址",
                "author": {"nickname": "作者"},
                "video": {
                    "play_addr": {"url_list": ["https://media.example.test/full.mp4"]}
                },
            },
        }
        page = (
            "<script type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )

        result = parse_metadata_from_html(page, SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "含视频地址")
        self.assertEqual(result["video_url"], "https://media.example.test/full.mp4")

    def test_fetches_video_url_with_playwright_when_direct_html_lacks_it(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "直出标题",
                "desc": "直出描述。",
                "author": {"nickname": "直出作者"},
            }
        }
        page = (
            "<script id='RENDER_DATA' type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )
        browser_result = {
            "ok": True,
            "title": "真机标题",
            "author": "真机作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
            "aweme_id": SAMPLE_ID,
            "video_url": "https://v3-web.douyinvod.com/play.mp4",
        }

        with (
            patch("src.fetcher.requests.get", return_value=_FakeResponse(page)),
            patch(
                "src.browser_fetcher.fetch_metadata_via_browser",
                return_value=browser_result,
            ) as browser,
        ):
            result = fetch_aweme_metadata(SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "直出标题")
        self.assertEqual(result["desc"], "直出描述。")
        self.assertEqual(result["video_url"], "")
        browser.assert_called_once_with(SAMPLE_ID)

    def test_uses_playwright_metadata_when_direct_page_is_blocked(self):
        browser_result = {
            "ok": True,
            "title": "浏览器标题",
            "author": "浏览器作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
            "aweme_id": SAMPLE_ID,
            "video_url": "https://v3-web.douyinvod.com/browser.mp4",
        }

        with (
            patch(
                "src.fetcher.requests.get",
                return_value=_FakeResponse("<html>verify browser</html>"),
            ),
            patch(
                "src.browser_fetcher.fetch_metadata_via_browser",
                return_value=browser_result,
            ) as browser,
        ):
            result = fetch_aweme_metadata(SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "浏览器标题")
        self.assertEqual(result["video_url"], "https://v3-web.douyinvod.com/browser.mp4")
        browser.assert_called_once_with(SAMPLE_ID)

    def test_missing_video_url_keeps_metadata_and_logs_v2_degradation(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "无视频地址",
                "author": {"nickname": "作者"},
            }
        }
        page = (
            "<script type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )
        browser_result = {
            "ok": True,
            "title": "无视频地址",
            "author": "作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
            "aweme_id": SAMPLE_ID,
            "video_url": "",
        }

        with (
            patch("src.fetcher.requests.get", return_value=_FakeResponse(page)),
            patch(
                "src.browser_fetcher.fetch_metadata_via_browser",
                return_value=browser_result,
            ),
        ):
            result = fetch_aweme_metadata(SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "无视频地址")
        self.assertEqual(result["video_url"], "")

    def test_initial_state_assignment_extracts_video_url(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "请求状态标题",
                "author": {"nickname": "状态作者"},
                "video": {
                    "play_addr": {
                        "url_list": ["https://v3-web.douyinvod.com/state.mp4"]
                    }
                },
            }
        }
        page = (
            "<script>window.__INITIAL_STATE__ = "
            + json.dumps(payload, ensure_ascii=False)
            + ";</script>"
        )

        result = parse_metadata_from_html(page, SAMPLE_ID)

        self.assertTrue(result["ok"])
        self.assertEqual(result["video_url"], "https://v3-web.douyinvod.com/state.mp4")

    def test_timeout_and_missing_metadata_are_structured_errors(self):
        with patch(
            "src.fetcher.requests.get",
            side_effect=http_requests.Timeout("offline fixture"),
        ):
            timeout = fetch_aweme_metadata(SAMPLE_ID)
        self.assertFalse(timeout["ok"])
        self.assertEqual(timeout["error_type"], "network_timeout")

        page = "<html><script type='application/json'>{}</script></html>"
        missing = parse_metadata_from_html(page, SAMPLE_ID)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error_type"], "metadata_not_found")


if __name__ == "__main__":
    unittest.main()
