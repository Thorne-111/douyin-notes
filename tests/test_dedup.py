from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.dedup import find_existing_note, is_duplicate


SAMPLE_ID = "7381234567890123456"


class DedupTests(unittest.TestCase):
    def test_same_id_is_duplicate_and_different_id_is_not(self):
        with TemporaryDirectory() as temp_dir:
            notes_root = Path(temp_dir) / "notes"
            category = notes_root / "编程"
            category.mkdir(parents=True)
            existing = category / f"{SAMPLE_ID}.md"
            existing.write_text("fixture", encoding="utf-8")

            self.assertTrue(is_duplicate(SAMPLE_ID, notes_root))
            self.assertFalse(is_duplicate("7399999999999999999", notes_root))
            self.assertEqual(find_existing_note(SAMPLE_ID, notes_root), existing)

            short_id_note = category / "123.md"
            short_id_note.write_text("fixture", encoding="utf-8")
            self.assertTrue(is_duplicate("123", notes_root))

    def test_missing_root_is_not_duplicate(self):
        with TemporaryDirectory() as temp_dir:
            self.assertFalse(is_duplicate(SAMPLE_ID, Path(temp_dir) / "absent"))

    def test_invalid_input_is_a_structured_error(self):
        result = is_duplicate("not-an-id", "notes")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "invalid_aweme_id")


if __name__ == "__main__":
    unittest.main()
