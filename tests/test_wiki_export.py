"""wiki 导出模式：frontmatter、评论区清洗、文件名、两个导出端点的 flavor 参数。"""

from __future__ import annotations

import io
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

import yaml

from api import repo
from api.app import create_app
from api.render import clean_page_text, note_to_markdown, note_to_wiki_markdown, wiki_filename
from db.migrate import now_iso

PAGE_TEXT = (
    "标题：AI大模型面试：一次讲透八大AI核心概念 #人工智能 #AI\n"
    "\n"
    "评论区：\n"
    "今天天气不错～\n"
    "2月前·山东\n"
    "作者赞过\n"
    "展开1条回复\n"
)
TRANSCRIPT = "面试 AI 稿第一轮基本就问这八个词 LLM Token Context Prompt Tool Agent MCP Skill"


def make_note(**overrides):
    note = {
        "id": "n_test0001",
        "aweme_id": "7693491362343226662",
        "title": "AI大模型面试：一次讲透八大AI核心概念 #人工智能 #AI #大模型 #Agent #ai新星计划",
        "author": "未知作者",
        "source_url": "https://www.douyin.com/video/7693491362343226662",
        "category_name": "AI",
        "note_version": "v4.0",
        "tags": ["人工智能", "大模型"],
        "created_at": "2026-12-27T13:33:34+08:00",
        "my_thoughts": "",
        "material": {
            "page_text": PAGE_TEXT,
            "transcript": TRANSCRIPT,
            "summary_points": ["要点一", "要点二"],
        },
    }
    note.update(overrides)
    return note


class RenderTests(unittest.TestCase):
    def test_frontmatter_is_valid_yaml_and_matches_note(self):
        markdown = note_to_wiki_markdown(make_note())
        self.assertTrue(markdown.startswith("---\n"))
        head, body = markdown[4:].split("\n---\n", 1)
        meta = yaml.safe_load(head)
        self.assertEqual(meta["title"], make_note()["title"])
        self.assertEqual(meta["aweme_id"], "7693491362343226662")
        self.assertEqual(meta["category"], "AI")
        self.assertEqual(meta["tags"], ["人工智能", "大模型"])
        self.assertEqual(meta["collected_at"], "2026-12-27")
        self.assertEqual(meta["source"], "https://www.douyin.com/video/7693491362343226662")
        # 正文里不该再出现元数据清单和 #话题 行
        self.assertNotIn("## 元数据", body)
        self.assertNotIn("## 话题标签", body)
        self.assertNotIn("作品ID：", body)

    def test_comment_section_is_stripped(self):
        self.assertEqual(clean_page_text(PAGE_TEXT), "")
        noisy = "视频开头讲了八个概念，后面逐个展开。\n评论区：\n2月前·山东\n作者赞过\n"
        self.assertEqual(
            clean_page_text(noisy), "视频开头讲了八个概念，后面逐个展开。"
        )
        markdown = note_to_wiki_markdown(make_note())
        self.assertNotIn("评论区", markdown)
        self.assertNotIn("作者赞过", markdown)
        self.assertNotIn("## 页面文本", markdown)  # 清洗后为空，整节不出现

    def test_points_come_before_transcript(self):
        markdown = note_to_wiki_markdown(make_note())
        self.assertLess(markdown.index("## 核心要点"), markdown.index("## 视频文字稿"))

    def test_wiki_filename_is_clean_and_dated(self):
        name = wiki_filename(make_note())
        self.assertEqual(name, "2026-12-27-AI大模型面试一次讲透八大AI核心概念.md")
        for bad in ('#', '：', ':', ' ', '/', '\\'):
            self.assertNotIn(bad, name)
        self.assertRegex(name, r"^\d{4}-\d{2}-\d{2}-.+\.md$")

    def test_falls_back_when_title_is_all_hashtags(self):
        note = make_note(title="#AI #大模型", created_at="2026-01-02T00:00:00+08:00")
        self.assertEqual(wiki_filename(note), "2026-01-02-7693491362343226662.md")

    def test_default_render_keeps_old_shape(self):
        """老格式不能被顺手改掉：修订回滚靠它解析。"""
        markdown = note_to_markdown(make_note())
        self.assertIn("## 元数据", markdown)
        self.assertIn("## 话题标签", markdown)
        self.assertTrue(markdown.startswith("# "))  # 没有 frontmatter


class ExportApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "app.db")
        self.app = create_app(self.db_path, start_runner=False)
        self.client = self.app.test_client()
        self.con = repo.get_connection(self.db_path)
        stamp = now_iso()
        self.con.execute(
            "INSERT INTO aweme (aweme_id, source_url, title, created_at, updated_at)"
            " VALUES ('7693491362343226662', 'https://www.douyin.com/video/7693491362343226662',"
            " 'AI大模型面试', ?, ?)", (stamp, stamp),
        )
        self.con.execute(
            "INSERT INTO note (id, aweme_id, category_id, title, note_version, summary_first,"
            " summary_count, has_page_text, has_transcript, has_summary, created_at, updated_at)"
            " VALUES ('n_wiki01', '7693491362343226662', 1, ?, 'v4.0', '要点一', 2, 1, 1, 1, ?, ?)",
            (make_note()["title"], stamp, stamp),
        )
        self.con.execute(
            "INSERT INTO note_material (note_id, page_text, transcript, summary_points,"
            " asr_engine, asr_model, fetched_at)"
            " VALUES ('n_wiki01', ?, ?, ?, 'sensevoice', 'model', ?)",
            (PAGE_TEXT, TRANSCRIPT, '["要点一","要点二"]', stamp),
        )
        self.con.commit()

    def tearDown(self):
        self.con.close()
        self._tmp.cleanup()

    def test_single_export_wiki_flavor(self):
        resp = self.client.get("/api/notes/n_wiki01/export.md?flavor=wiki")
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True)
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("aweme_id:", text)
        disposition = resp.headers["Content-Disposition"]
        self.assertIn("2026-", disposition)
        # 文件名里不留 # 与全角冒号
        self.assertNotIn("%23", disposition)

    def test_single_export_default_flavor_unchanged(self):
        text = self.client.get("/api/notes/n_wiki01/export.md").get_data(as_text=True)
        self.assertFalse(text.startswith("---"))
        self.assertIn("## 元数据", text)

    def test_library_zip_wiki_flavor_has_no_index(self):
        resp = self.client.get("/api/export.zip?flavor=wiki")
        self.assertEqual(resp.status_code, 200)
        names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
        self.assertNotIn("INDEX.md", names)
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^notes/AI/\d{4}-\d{2}-\d{2}-.+\.md$")
        body = zipfile.ZipFile(io.BytesIO(resp.data)).read(names[0]).decode("utf-8")
        self.assertTrue(body.startswith("---\n"))

    def test_library_zip_default_flavor_still_has_index(self):
        names = zipfile.ZipFile(io.BytesIO(self.client.get("/api/export.zip").data)).namelist()
        self.assertIn("INDEX.md", names)


if __name__ == "__main__":
    unittest.main()
