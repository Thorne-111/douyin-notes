from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.catalog import create_category, refresh_catalog
from src.note_writer import render_note


class CatalogTests(unittest.TestCase):
    def _write_note(self, category_path, aweme_id, title, recorded_date):
        category_path.mkdir(parents=True, exist_ok=True)
        metadata = {
            "ok": True,
            "title": title,
            "author": "目录测试作者",
            "source_url": f"https://www.douyin.com/video/{aweme_id}",
            "aweme_id": aweme_id,
        }
        markdown = render_note(metadata, collected_date=recorded_date)
        (category_path / f"{aweme_id}.md").write_text(markdown, encoding="utf-8")

    def test_index_lists_only_notes_from_its_own_category(self):
        with TemporaryDirectory() as temp_dir:
            notes_root = Path(temp_dir) / "notes"
            ai_path = notes_root / "AI"
            finance_path = notes_root / "理财"
            self._write_note(
                ai_path, "7381234567890123456", "理解注意力机制", "2026-12-26"
            )
            self._write_note(
                finance_path, "7391234567890123456", "基金定投入门", "2026-12-26"
            )

            result = refresh_catalog(notes_root, "AI")
            self.assertTrue(result["ok"])
            index = (ai_path / "INDEX.md").read_text(encoding="utf-8")

            self.assertIn("理解注意力机制", index)
            self.assertIn("[7381234567890123456.md](7381234567890123456.md)", index)
            self.assertNotIn("基金定投入门", index)
            self.assertNotIn("7391234567890123456.md", index)

    def test_multiple_notes_produce_one_table_row_each_in_date_order(self):
        with TemporaryDirectory() as temp_dir:
            notes_root = Path(temp_dir) / "notes"
            category_path = notes_root / "编程"
            self._write_note(
                category_path, "7381234567890123456", "旧笔记", "2026-12-20"
            )
            self._write_note(
                category_path, "7391234567890123456", "新笔记", "2026-12-26"
            )

            result = refresh_catalog(notes_root, "编程")
            self.assertTrue(result["ok"])
            self.assertEqual(result["count"], 2)
            lines = (category_path / "INDEX.md").read_text(encoding="utf-8").splitlines()
            data_rows = [line for line in lines if line.startswith("| 2026-")]

            self.assertEqual(len(data_rows), 2)
            self.assertIn("新笔记", data_rows[0])
            self.assertIn("旧笔记", data_rows[1])

    def test_create_category_builds_empty_index_and_rejects_traversal(self):
        with TemporaryDirectory() as temp_dir:
            notes_root = Path(temp_dir) / "notes"
            created = create_category(notes_root, "学习")
            self.assertTrue(created["ok"])
            index = Path(created["index_path"]).read_text(encoding="utf-8")
            self.assertIn("# 学习 笔记目录", index)
            self.assertIn("共 0 篇。", index)

            rejected = refresh_catalog(notes_root, "../越界")
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["error_type"], "invalid_category")


if __name__ == "__main__":
    unittest.main()
