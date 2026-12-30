import json
import sys
import types
import unittest
from unittest.mock import patch

from src.browser_fetcher import (
    extract_page_text_from_html,
    fetch_metadata_via_browser,
    fetch_page_text_via_browser,
)


SAMPLE_ID = "7381234567890123456"


class _FakeElement:
    def __init__(
        self,
        *,
        current_src="",
        attr_src="",
        text="",
        on_click=None,
    ):
        self.current_src = current_src
        self.attr_src = attr_src
        self.text = text
        self._on_click = on_click

    def evaluate(self, _script):
        return self.current_src or self.attr_src

    def get_attribute(self, name):
        if name == "src":
            return self.attr_src
        return ""

    def inner_text(self):
        return self.text

    def text_content(self):
        return self.text

    def click(self, **_kwargs):
        if self._on_click is not None:
            self._on_click()


class _FakeLocator:
    def __init__(self, elements=None):
        self._elements = [
            element if isinstance(element, _FakeElement) else _FakeElement(text=str(element))
            for element in (elements or [])
        ]

    def count(self):
        return len(self._elements)

    @property
    def first(self):
        return self._elements[0]

    def nth(self, index):
        return self._elements[index]

    def all_inner_texts(self):
        return [element.inner_text() for element in self._elements]

    def get_attribute(self, name):
        if not self._elements:
            return None
        return self._elements[0].get_attribute(name)

    def click(self, **kwargs):
        if self._elements:
            self._elements[0].click(**kwargs)


class _FakeMouse:
    def __init__(self, page):
        self._page = page

    def wheel(self, delta_x, delta_y):
        self._page.calls.append(("wheel", delta_x, delta_y))
        if self._page.wheel_error:
            raise RuntimeError(self._page.wheel_error)


class _FakePage:
    def __init__(
        self,
        *,
        html,
        state=None,
        videos=None,
        locator_texts=None,
        role_elements=None,
        text_expand_elements=None,
        timeout_error_ms=None,
        load_state_error=None,
        wheel_error=None,
        calls=None,
    ):
        self._html = html
        self._state = state
        self._videos = videos or []
        self._locator_texts = locator_texts or {}
        self._role_elements = role_elements or []
        self._text_expand_elements = text_expand_elements or []
        self.timeout_error_ms = timeout_error_ms
        self.load_state_error = load_state_error
        self.wheel_error = wheel_error
        self.calls = calls if calls is not None else []
        self.mouse = _FakeMouse(self)
        self.url = ""

    def goto(self, url, **_kwargs):
        self.url = url
        self.calls.append(("goto", url))

    def wait_for_timeout(self, timeout):
        self.calls.append(("wait_for_timeout", timeout))
        configured_errors = self.timeout_error_ms
        if configured_errors == timeout or (
            isinstance(configured_errors, (list, set, tuple))
            and timeout in configured_errors
        ):
            raise RuntimeError(f"wait {timeout}ms failed")

    def wait_for_load_state(self, state, timeout=None):
        self.calls.append(("wait_for_load_state", state, timeout))
        if self.load_state_error:
            raise RuntimeError(self.load_state_error)
        return None

    def content(self):
        self.calls.append(("content",))
        return self._html

    def title(self):
        return "测试页面"

    def evaluate(self, script):
        self.calls.append(("evaluate", script))
        if "__INITIAL_STATE__" in script:
            return self._state
        return None

    def get_by_role(self, role, name=None):
        name_pattern = getattr(name, "pattern", name)
        self.calls.append(("get_by_role", role, name_pattern))
        return _FakeLocator(self._role_elements)

    def locator(self, selector):
        self.calls.append(("locator", selector))
        if selector == "video":
            return _FakeLocator(self._videos)
        if selector == "text=展开":
            return _FakeLocator(self._text_expand_elements)
        return _FakeLocator(self._locator_texts.get(selector, []))


class _FakeContext:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page

    def close(self):
        return None


class _FakeBrowser:
    def __init__(self, context):
        self.context = context

    def new_context(self, **_kwargs):
        return self.context

    def close(self):
        return None


class _FakeChromium:
    def __init__(self, browser):
        self.browser = browser

    def launch(self, **_kwargs):
        return self.browser


class _FakePlaywright:
    def __init__(self, page):
        self.chromium = _FakeChromium(_FakeBrowser(_FakeContext(page)))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _run_browser_call(page, callback):
    fake_package = types.ModuleType("playwright")
    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: _FakePlaywright(page)
    fake_package.sync_api = fake_sync_api
    with patch.dict(
        sys.modules,
        {"playwright": fake_package, "playwright.sync_api": fake_sync_api},
    ):
        return callback()


def _run_browser(page):
    return _run_browser_call(
        page, lambda: fetch_metadata_via_browser(SAMPLE_ID, timeout_ms=500)
    )


class BrowserFetcherTests(unittest.TestCase):
    def test_reads_video_url_from_live_initial_state(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "运行时状态标题",
                "author": {"nickname": "状态作者"},
                "video": {
                    "play_addr": {
                        "url_list": ["https://v3-web.douyinvod.com/state.mp4"]
                    }
                },
            }
        }
        page = _FakePage(
            html="<script>window.__INITIAL_STATE__ = {broken: undefined};</script>",
            state=state,
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "运行时状态标题")
        self.assertEqual(result["video_url"], "https://v3-web.douyinvod.com/state.mp4")
        self.assertEqual(page.url, f"https://www.douyin.com/video/{SAMPLE_ID}")

    def test_does_not_collect_video_url_from_dom_for_page_text(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "DOM 视频标题",
                "author": {"nickname": "DOM 作者"},
            }
        }
        page = _FakePage(
            html="<script>window.__INITIAL_STATE__ = {broken: undefined};</script>",
            state=state,
            videos=[
                _FakeElement(
                    current_src="https://v3-web.douyinvod.com/dom.mp4",
                    attr_src="blob:https://www.douyin.com/fake",
                )
            ],
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "DOM 视频标题")
        self.assertEqual(result["video_url"], "")
        self.assertEqual(result["page_text"], "标题：DOM 视频标题")
        self.assertNotIn(("locator", "video"), page.calls)

    def test_collects_title_description_subtitles_and_comments_from_live_state(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "完整页面标题",
                "desc": "完整视频描述。",
                "author": {"nickname": "作者"},
                "video": {
                    "play_addr": {
                        "url_list": ["https://v3-web.douyinvod.com/page.mp4"]
                    },
                    "caption_infos": [
                        {"text": "第一句字幕"},
                        {"caption_content": "第二句字幕"},
                    ],
                },
                "comments": [
                    {"text": "第一条评论"},
                    {"content": "第二条评论"},
                ],
            }
        }
        page = _FakePage(
            html="<html><body>rendered</body></html>",
            state=state,
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(result["subtitles"], ["第一句字幕", "第二句字幕"])
        self.assertEqual(result["comments"], ["第一条评论", "第二条评论"])
        page_text = result["page_text"]
        self.assertIn("标题：完整页面标题", page_text)
        self.assertIn("描述：完整视频描述。", page_text)
        self.assertIn("字幕：\n第一句字幕\n第二句字幕", page_text)
        self.assertIn("评论区：\n第一条评论\n第二条评论", page_text)

    def test_fetch_page_text_via_browser_returns_structured_page_text(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "页面文本标题",
                "desc": "页面文本描述。",
                "author": {"nickname": "作者"},
                "comments": [{"text": "评论内容"}],
            }
        }
        page = _FakePage(html="<html></html>", state=state)

        result = _run_browser_call(
            page,
            lambda: fetch_page_text_via_browser(SAMPLE_ID, timeout_ms=500),
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["aweme_id"], SAMPLE_ID)
        self.assertIn("标题：页面文本标题", result["page_text"])
        self.assertIn("描述：页面文本描述。", result["page_text"])
        self.assertIn("评论区：\n评论内容", result["page_text"])

    def test_navigation_pipeline_waits_clicks_expand_and_scrolls_comments(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "流程测试标题",
                "author": {"nickname": "作者"},
            }
        }
        calls = []
        page = _FakePage(
            html="<html></html>",
            state=state,
            role_elements=[
                _FakeElement(
                    text="展开更多",
                    on_click=lambda: calls.append(("click", "role")),
                )
            ],
            calls=calls,
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        expected_prefix = [
            ("goto", f"https://www.douyin.com/video/{SAMPLE_ID}"),
            ("wait_for_timeout", 2000),
            ("wait_for_load_state", "networkidle", 15000),
            ("get_by_role", "button", "展开"),
            ("click", "role"),
            ("wheel", 0, 1000),
            ("wait_for_timeout", 1000),
            ("wheel", 0, 1000),
            ("wait_for_timeout", 1000),
        ]
        self.assertEqual(calls[: len(expected_prefix)], expected_prefix)
        self.assertEqual(calls[len(expected_prefix)], ("content",))

    def test_expand_button_falls_back_to_text_locator(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "文本兜底标题",
                "author": {"nickname": "作者"},
            }
        }
        calls = []
        page = _FakePage(
            html="<html></html>",
            state=state,
            text_expand_elements=[
                _FakeElement(
                    text="展开",
                    on_click=lambda: calls.append(("click", "text")),
                )
            ],
            calls=calls,
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertIn(("click", "text"), calls)
        self.assertLess(
            calls.index(("locator", "text=展开")),
            calls.index(("wheel", 0, 1000)),
        )

    def test_expand_click_failure_is_logged_and_extraction_continues(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "点击失败标题",
                "author": {"nickname": "作者"},
            }
        }

        def fail_click():
            raise RuntimeError("按钮被遮挡")

        page = _FakePage(
            html="<html></html>",
            state=state,
            text_expand_elements=[_FakeElement(text="展开", on_click=fail_click)],
        )

        with self.assertLogs("src.browser_fetcher", level="WARNING") as captured:
            result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "点击失败标题")
        logs = "\n".join(captured.output)
        self.assertIn("点击展开按钮失败", logs)
        self.assertIn("未找到或未能点击展开按钮", logs)
        self.assertEqual(
            [call for call in page.calls if call == ("wheel", 0, 1000)],
            [("wheel", 0, 1000), ("wheel", 0, 1000)],
        )

    def test_wait_and_scroll_failures_are_logged_without_aborting(self):
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "容错测试标题",
                "author": {"nickname": "作者"},
            }
        }
        page = _FakePage(
            html="<html></html>",
            state=state,
            timeout_error_ms={2000, 1000},
            load_state_error="networkidle timeout",
            wheel_error="wheel unavailable",
        )

        with self.assertLogs("src.browser_fetcher", level="WARNING") as captured:
            result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "容错测试标题")
        logs = "\n".join(captured.output)
        self.assertIn("硬等待失败", logs)
        self.assertIn("networkidle", logs)
        self.assertIn("滚动页面触发评论懒加载失败", logs)
        self.assertIn("滚动后等待评论加载失败", logs)
        self.assertEqual(
            [call[1] for call in page.calls if call[0] == "wait_for_timeout"],
            [2000, 1000, 1000],
        )
        self.assertEqual(
            [call for call in page.calls if call[0] == "wheel"],
            [("wheel", 0, 1000), ("wheel", 0, 1000)],
        )

    def test_prefers_semantic_selectors_and_keeps_fuzzy_fallbacks(self):
        description = "原始描述覆盖视频背景、核心观点与补充信息。" * 4
        expanded = "展开后可见的完整描述，包含更多细节和上下文。" * 4
        semantic_subtitle = "来自语义字幕选择器的内容。" * 4
        fuzzy_subtitle = "来自模糊字幕选择器的兜底内容。" * 3
        comment_lines = [
            "第一条语义评论包含对视频观点的复述。" * 2,
            "第二条语义评论补充了实际经验。" * 2,
            "第三条语义评论提出了不同角度的疑问。" * 2,
        ]
        fuzzy_comment = "来自模糊评论选择器的兜底评论。" * 2
        state = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "语义选择器标题",
                "desc": description,
                "author": {"nickname": "作者"},
            }
        }
        page = _FakePage(
            html="<html></html>",
            state=state,
            locator_texts={
                '[data-e2e="video-desc"]': [expanded],
                '[data-e2e*="subtitle"]': [semantic_subtitle],
                '[class*="subtitle"]': [fuzzy_subtitle],
                '[data-e2e="comment-list"]': ["\n".join(comment_lines)],
                '[data-e2e*="comment-item"]': [fuzzy_comment],
            },
        )

        result = _run_browser(page)

        self.assertTrue(result["ok"])
        self.assertEqual(
            result["subtitles"],
            [expanded, semantic_subtitle, fuzzy_subtitle],
        )
        self.assertEqual(result["comments"], comment_lines + [fuzzy_comment])
        self.assertGreaterEqual(len(result["page_text"]), 300)
        selectors = [
            call[1]
            for call in page.calls
            if call[0] == "locator" and call[1] != "text=展开"
        ]
        self.assertEqual(
            selectors[:6],
            [
                '[data-e2e="video-desc"]',
                '[data-e2e*="subtitle"]',
                '[data-e2e*="caption"]',
                '[class*="subtitle"]',
                '[class*="Subtitle"]',
                '[data-e2e="comment-list"]',
            ],
        )
        self.assertLess(
            selectors.index('[data-e2e="comment-list"]'),
            selectors.index('[data-e2e*="comment-item"]'),
        )

    def test_extracts_page_text_from_embedded_html_fixture(self):
        payload = {
            "aweme_detail": {
                "aweme_id": SAMPLE_ID,
                "title": "离线标题",
                "desc": "离线描述。",
                "video": {
                    "subtitle_infos": [{"text": "离线字幕"}],
                },
                "comment_list": [{"text": "离线评论"}],
            }
        }
        page = (
            "<script type='application/json'>"
            + json.dumps(payload, ensure_ascii=False)
            + "</script>"
        )

        page_text = extract_page_text_from_html(page, SAMPLE_ID)

        self.assertIn("标题：离线标题", page_text)
        self.assertIn("描述：离线描述。", page_text)
        self.assertIn("字幕：\n离线字幕", page_text)
        self.assertIn("评论区：\n离线评论", page_text)


if __name__ == "__main__":
    unittest.main()
