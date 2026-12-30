import re
import unittest

from src.note_writer import render_note


SAMPLE_ID = "7381234567890123456"


class NoteWriterTests(unittest.TestCase):
    def test_renders_complete_v2_note_structure(self):
        description = (
            "生成器通过 yield 逐步返回值。"
            "调用 next 时从暂停处继续执行。\n"
            "它适合处理大数据流。"
            "完整描述及 #Python# #异步编程# #学习笔记#。"
        )
        metadata = {
            "ok": True,
            "title": "理解 Python 生成器",
            "author": "示例作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}?bad=1",
            "aweme_id": SAMPLE_ID,
            "create_time": "2026-12-20",
            "digg_count": 128,
            "comment_count": "36",
            "collect_count": 0,
            "desc": description,
            "tags": "#Python #异步编程 #学习笔记",
        }
        markdown = render_note(metadata, collected_date="2026-12-26")

        self.assertIsInstance(markdown, str)
        self.assertEqual(
            [line for line in markdown.splitlines() if line.startswith("## ")],
            [
                "## 元数据",
                "## 互动数据",
                "## 话题标签",
                "## 视频描述",
                "## 核心要点",
                "## 我的思考",
            ],
        )
        self.assertIn("# 理解 Python 生成器", markdown)
        self.assertIn("- 作者：示例作者", markdown)
        self.assertIn(f"- 原链接：https://www.douyin.com/video/{SAMPLE_ID}", markdown)
        self.assertIn(f"- 作品ID：{SAMPLE_ID}", markdown)
        self.assertIn("- 发布日期：2026-12-20", markdown)
        self.assertIn("- 收录日期：2026-12-26", markdown)
        self.assertIn("- 点赞：128", markdown)
        self.assertIn("- 评论：36", markdown)
        self.assertIn("- 收藏：0", markdown)
        self.assertIn("- 分享：未知", markdown)

        tag_block = markdown.split("## 话题标签\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(tag_block, "#Python #异步编程 #学习笔记")
        self.assertIn(f"## 视频描述\n{description}\n\n## 核心要点", markdown)

        points_block = markdown.split("## 核心要点\n\n", 1)[1].split(
            "\n## 我的思考", 1
        )[0]
        points = re.findall(r"^\d+\. (.+)$", points_block, flags=re.MULTILINE)
        self.assertEqual(len(points), 4)
        self.assertTrue(points[0].startswith("生成器通过 yield"))
        self.assertTrue(points[-1].endswith("完整描述及 #Python# #异步编程# #学习笔记#"))
        self.assertIn("（待人工补充）", markdown)

    def test_missing_optional_fields_render_unknown_values_and_three_points(self):
        metadata = {
            "ok": True,
            "title": "仅有标题",
            "author": "作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
            "aweme_id": SAMPLE_ID,
        }

        markdown = render_note(metadata, collected_date="2026-12-26")

        self.assertIsInstance(markdown, str)
        self.assertIn("- 发布日期：未知", markdown)
        for label in ("点赞", "评论", "收藏", "分享"):
            self.assertIn(f"- {label}：未知", markdown)
        self.assertIn("## 话题标签\n[]\n\n", markdown)
        self.assertNotIn("（无）", markdown)
        self.assertIn("## 视频描述\n（无描述）", markdown)
        points_block = markdown.split("## 核心要点\n\n", 1)[1].split(
            "\n## 我的思考", 1
        )[0]
        points = re.findall(r"^\d+\. (.+)$", points_block, flags=re.MULTILINE)
        self.assertEqual(len(points), 3)
        self.assertIn("笔记说明：核心要点由标题、视频描述和话题标签自动提炼", markdown)
        self.assertGreater(len(markdown), 300)
        self.assertGreater(len("".join(markdown.split())), 300)

    def test_unknown_author_is_explicit_in_note(self):
        for author in (None, "", "  ", "未知", "未知作者", "unknown"):
            with self.subTest(author=author):
                metadata = {
                    "ok": True,
                    "title": "标题",
                    "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
                    "aweme_id": SAMPLE_ID,
                }
                if author is not None:
                    metadata["author"] = author

                markdown = render_note(metadata, collected_date="2026-12-26")

                self.assertIsInstance(markdown, str)
                self.assertIn("- 作者：作者信息抓取失败", markdown)
                self.assertNotIn("- 作者：未知", markdown)

    def test_renders_v3_note_with_truncated_transcript_and_ai_points(self):
        metadata = {
            "ok": True,
            "title": "Python 生成器实战",
            "author": "示例作者",
            "aweme_id": SAMPLE_ID,
            "desc": "视频描述",
            "tags": "#Python #生成器",
        }
        transcript = "甲" * 2100
        points = [f"第{i}条有实质内容的 AI 要点" for i in range(1, 7)]

        markdown = render_note(
            metadata,
            collected_date="2026-12-26",
            transcript=transcript,
            summary_points=points,
        )

        self.assertIsInstance(markdown, str)
        self.assertEqual(
            [line for line in markdown.splitlines() if line.startswith("## ")],
            [
                "## 元数据",
                "## 互动数据",
                "## 话题标签",
                "## 视频描述",
                "## 视频文字稿",
                "## AI 总结的核心要点",
                "## 我的思考",
            ],
        )
        transcript_block = markdown.split("## 视频文字稿\n", 1)[1].split(
            "\n\n## AI 总结的核心要点", 1
        )[0]
        self.assertEqual(len(transcript_block), 2000)
        self.assertNotIn("## 核心要点", markdown)
        for index, point in enumerate(points, 1):
            self.assertIn(f"{index}. {point}", markdown)
        self.assertGreaterEqual(len(markdown), 500)
        minimal = render_note(
            metadata,
            collected_date="2026-12-26",
            transcript="短转写",
            summary_points=[f"要点 {index}" for index in range(1, 6)],
        )
        self.assertIsInstance(minimal, str)
        self.assertGreaterEqual(len(minimal), 500)

    def test_either_missing_enrichment_falls_back_to_complete_v2_note(self):
        metadata = {
            "ok": True,
            "title": "回退测试",
            "author": "作者",
            "aweme_id": SAMPLE_ID,
            "desc": "第一句。第二句。第三句。",
        }
        points = [f"AI 要点 {index}" for index in range(1, 6)]
        cases = (
            {"transcript": None, "summary_points": points},
            {"transcript": "有效转写", "summary_points": points[:4]},
        )

        for values in cases:
            with self.subTest(values=values):
                markdown = render_note(
                    metadata,
                    collected_date="2026-12-26",
                    transcript=values["transcript"],
                    summary_points=values["summary_points"],
                )
                self.assertIsInstance(markdown, str)
                self.assertIn("## 核心要点", markdown)
                self.assertNotIn("## ASR 转写", markdown)
                self.assertNotIn("## 视频文字稿", markdown)
                self.assertNotIn("## AI 总结的核心要点", markdown)

    def test_renders_page_text_and_ai_points_without_asr_heading(self):
        metadata = {
            "ok": True,
            "title": "页面文本总结",
            "author": "示例作者",
            "aweme_id": SAMPLE_ID,
            "desc": "视频描述",
            "tags": "#AI #总结",
        }
        page_text = (
            "标题：页面文本总结\n\n描述：视频描述\n\n"
            "字幕：\n关键字幕\n\n评论区：\n有价值的评论"
        )
        points = [f"第{i}条页面总结要点" for i in range(1, 6)]

        markdown = render_note(
            metadata,
            collected_date="2026-12-26",
            page_text=page_text,
            summary_points=points,
        )

        self.assertIsInstance(markdown, str)
        self.assertEqual(
            [line for line in markdown.splitlines() if line.startswith("## ")],
            [
                "## 元数据",
                "## 互动数据",
                "## 话题标签",
                "## 视频描述",
                "## 页面文本",
                "## AI 总结的核心要点",
                "## 我的思考",
            ],
        )
        self.assertIn(f"## 页面文本\n{page_text}", markdown)
        self.assertNotIn("## ASR 转写", markdown)
        self.assertNotIn("## 视频文字稿", markdown)
        for index, point in enumerate(points, 1):
            self.assertIn(f"{index}. {point}", markdown)
        fallback = render_note(
            metadata,
            collected_date="2026-12-26",
            page_text="",
            summary_points=points,
        )
        self.assertIsInstance(fallback, str)
        self.assertIn("## 核心要点", fallback)
        self.assertNotIn("## 页面文本", fallback)

    def test_renders_transcript_after_page_text_in_v4_note(self):
        metadata = {
            "ok": True,
            "title": "文字稿与页面文本",
            "author": "示例作者",
            "aweme_id": SAMPLE_ID,
            "desc": "视频描述",
            "tags": "#AI #总结",
        }
        page_text = "标题：文字稿与页面文本\n\n评论区：\n用户反馈很实用"
        transcript = "第一段说明原理。\n第二段演示操作步骤。"
        points = [f"第{i}条综合要点" for i in range(1, 6)]

        markdown = render_note(
            metadata,
            collected_date="2026-12-27",
            page_text=page_text,
            transcript=transcript,
            summary_points=points,
        )

        self.assertIsInstance(markdown, str)
        self.assertEqual(
            [line for line in markdown.splitlines() if line.startswith("## ")],
            [
                "## 元数据",
                "## 互动数据",
                "## 话题标签",
                "## 视频描述",
                "## 页面文本",
                "## 视频文字稿",
                "## AI 总结的核心要点",
                "## 我的思考",
            ],
        )
        self.assertIn(
            f"## 页面文本\n{page_text}\n\n"
            f"## 视频文字稿\n{transcript}\n\n"
            "## AI 总结的核心要点",
            markdown,
        )
        self.assertIn("核心要点由大模型综合视频文字稿和页面文本自动总结", markdown)

    def test_invalid_date_returns_error(self):
        metadata = {
            "ok": True,
            "title": "标题",
            "author": "作者",
            "source_url": f"https://www.douyin.com/video/{SAMPLE_ID}",
            "aweme_id": SAMPLE_ID,
        }
        invalid_date = render_note(metadata, collected_date="2026-02-30")
        self.assertFalse(invalid_date["ok"])
        self.assertEqual(invalid_date["error_type"], "invalid_date")


if __name__ == "__main__":
    unittest.main()
