import json
import os
import unittest
from unittest.mock import Mock, patch

from src.summarizer import parse_summary_points, summarize_text, summarize_video_url


class _FakeCompletions:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


class _FakeClient:
    def __init__(self, response=None, error=None):
        self.completions = _FakeCompletions(response=response, error=error)
        self.chat = Mock(completions=self.completions)


def _response(content):
    message = Mock(content=content)
    return Mock(choices=[Mock(message=message)])


class SummarizerTests(unittest.TestCase):
    def test_calls_openai_compatible_client_and_returns_five_to_eight_points(self):
        content = (
            '["第一条核心观点", "第二条关键论据", "第三条实施步骤", '
            '"第四条注意事项", "第五条结论"]'
        )
        client = _FakeClient(response=_response(content))

        result = summarize_text("这是一段包含知识点的转写。", client=client, model="local-model")

        self.assertEqual(
            result,
            ["第一条核心观点", "第二条关键论据", "第三条实施步骤", "第四条注意事项", "第五条结论"],
        )
        call = client.completions.calls[0]
        self.assertEqual(call["model"], "local-model")
        self.assertIn("5 到 8 条", call["messages"][0]["content"])
        self.assertIn("这是一段包含知识点的转写", call["messages"][1]["content"])

    def test_parses_fenced_json_numbered_lines_and_truncates_to_eight(self):
        json_points = [f"要点 {index}" for index in range(1, 10)]
        fenced = "```json\n" + json.dumps(json_points, ensure_ascii=False) + "\n```"
        numbered = "\n".join(f"{index}. 第{index}条结论" for index in range(1, 6))

        self.assertEqual(parse_summary_points(fenced), json_points[:8])
        self.assertEqual(
            parse_summary_points(numbered),
            [f"第{index}条结论" for index in range(1, 6)],
        )

    def test_missing_api_key_returns_structured_error_without_creating_client(self):
        with patch.dict(os.environ, {}, clear=True), patch("src.summarizer._create_client") as factory:
            result = summarize_text("有效转写")

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "summary_error")
        self.assertIn("OPENAI_API_KEY", result["message"])
        factory.assert_not_called()

    def test_empty_transcript_model_failure_and_invalid_points_are_structured_errors(self):
        empty = summarize_text("  ", client=_FakeClient())
        failed = summarize_text(
            "有效转写",
            client=_FakeClient(error=RuntimeError("service unavailable")),
        )
        too_short = summarize_text(
            "有效转写",
            client=_FakeClient(response=_response('["只有一条"]')),
        )

        for result in (empty, failed, too_short):
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_type"], "summary_error")
        self.assertIn("service unavailable", failed["message"])

    def test_uses_environment_credentials_with_dependency_injection_boundary(self):
        client = _FakeClient(
            response=_response('["一", "二", "三", "四", "五"]')
        )
        with patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": "https://example.test/v1"},
            clear=True,
        ), patch("src.summarizer._create_client", return_value=client) as factory:
            result = summarize_text("转写内容")

        self.assertEqual(result, ["一", "二", "三", "四", "五"])
        factory.assert_called_once_with("test-key", "https://example.test/v1", 60.0)

    def test_summarize_video_url_sends_link_and_page_text_to_model(self):
        points = [f"页面总结要点 {index}" for index in range(1, 6)]
        client = _FakeClient(response=_response(json.dumps(points, ensure_ascii=False)))
        page_text = "标题：测试标题\n\n描述：测试描述。\n\n评论区：\n测试评论"

        result = summarize_video_url(
            "https://www.douyin.com/video/7381234567890123456",
            page_text,
            client=client,
            model="local-model",
        )

        self.assertEqual(result, points)
        call = client.completions.calls[0]
        self.assertEqual(call["model"], "local-model")
        self.assertIn("页面文本", call["messages"][0]["content"])
        self.assertIn("https://www.douyin.com/video/7381234567890123456", call["messages"][1]["content"])
        self.assertIn(page_text, call["messages"][1]["content"])

    def test_summarize_video_url_combines_transcript_and_page_text(self):
        points = [f"综合总结要点 {index}" for index in range(1, 6)]
        client = _FakeClient(response=_response(json.dumps(points, ensure_ascii=False)))
        page_text = "评论区：观众认为步骤实用，也有用户提出反例。"
        transcript = "视频先解释原理，再演示三个操作步骤。"

        result = summarize_video_url(
            "https://www.douyin.com/video/7381234567890123456",
            page_text,
            transcript,
            client=client,
            model="local-model",
        )

        self.assertEqual(result, points)
        call = client.completions.calls[0]
        system_prompt = call["messages"][0]["content"]
        user_prompt = call["messages"][1]["content"]
        self.assertIn("视频文字稿", system_prompt)
        self.assertIn("页面文本", system_prompt)
        self.assertIn("用户反响", system_prompt)
        self.assertIn(f"视频文字稿：\n{transcript}", user_prompt)
        self.assertIn(f"页面文本：\n{page_text}", user_prompt)

    def test_summarize_video_url_with_empty_link_is_structured_error(self):
        result = summarize_video_url("  ", "页面文本", client=_FakeClient())

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "summary_error")


if __name__ == "__main__":
    unittest.main()
