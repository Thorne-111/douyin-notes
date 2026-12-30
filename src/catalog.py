"""Create category folders and refresh their Markdown index pages."""

from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import re
from typing import Any

from .errors import FILE_ERROR, INVALID_CATEGORY, error_result


_TITLE_RE = re.compile(r"^# ([^\r\n]+)$", re.MULTILINE)
_DATE_RE = re.compile(r"^- 收录日期：([0-9]{4}-[0-9]{2}-[0-9]{2})$", re.MULTILINE)


def _validate_category(notes_root: Any, category: Any) -> dict[str, Any] | None:
    if not isinstance(notes_root, (str, os.PathLike)):
        return error_result(FILE_ERROR, "notes_root 必须是有效路径")
    if (
        not isinstance(category, str)
        or not category.strip()
        or category in {".", ".."}
        or "\x00" in category
        or any(ord(character) < 32 for character in category)
        or any(separator in category for separator in ("/", "\\"))
    ):
        return error_result(INVALID_CATEGORY, "分类名必须是非空单层目录名")
    return None


def _category_path(notes_root: str | os.PathLike[str], category: str) -> Path:
    root = Path(notes_root)
    candidate = (root / category).resolve()
    resolved_root = root.resolve()
    if candidate == resolved_root or resolved_root not in candidate.parents:
        raise ValueError("category leaves notes_root")
    return candidate


def _read_summary(note_path: Path) -> tuple[str, str, str]:
    text = note_path.read_text(encoding="utf-8")
    title_match = _TITLE_RE.search(text)
    date_match = _DATE_RE.search(text)
    if not title_match or not date_match:
        raise ValueError(f"note is missing title or date: {note_path.name}")

    title = re.sub(r"\s+", " ", title_match.group(1)).strip()
    recorded_date = date.fromisoformat(date_match.group(1)).isoformat()
    return recorded_date, title, note_path.name


def _escape_table_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _escape_link_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _render_index(category: str, entries: list[tuple[str, str, str]]) -> str:
    lines = [
        f"# {category} 笔记目录",
        "",
        f"共 {len(entries)} 篇。",
        "",
        "| 日期 | 标题 | 笔记 |",
        "| --- | --- | --- |",
    ]
    for recorded_date, title, filename in entries:
        safe_title = _escape_table_text(title)
        safe_name = _escape_link_label(filename)
        lines.append(f"| {recorded_date} | {safe_title} | [{safe_name}]({filename}) |")
    return "\n".join(lines) + "\n"


def refresh_catalog(
    notes_root: str | os.PathLike[str], category: str
) -> dict[str, Any]:
    """Create ``notes/<category>/`` if needed and rebuild its ``INDEX.md``."""

    try:
        invalid = _validate_category(notes_root, category)
        if invalid:
            return invalid

        category_path = _category_path(notes_root, category)
        category_path.mkdir(parents=True, exist_ok=True)

        entries = [
            _read_summary(note_path)
            for note_path in category_path.iterdir()
            if note_path.is_file()
            and note_path.suffix.lower() == ".md"
            and note_path.name.lower() != "index.md"
        ]
        entries.sort(key=lambda entry: (entry[0], entry[1], entry[2]), reverse=True)

        index_path = category_path / "INDEX.md"
        with index_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(_render_index(category, entries))
        return {
            "ok": True,
            "category": category,
            "index_path": str(index_path),
            "count": len(entries),
        }
    except Exception:
        return error_result(FILE_ERROR, "刷新分类目录失败")


def create_category(
    notes_root: str | os.PathLike[str], category: str
) -> dict[str, Any]:
    """Ensure a category and its index exist, returning structured status."""

    try:
        invalid = _validate_category(notes_root, category)
        if invalid:
            return invalid
        index_path = _category_path(notes_root, category) / "INDEX.md"
        created_index = not index_path.exists()
        result = refresh_catalog(notes_root, category)
        if not isinstance(result, dict) or not result.get("ok"):
            return result if isinstance(result, dict) else error_result(FILE_ERROR, "创建分类失败")
        result["created_index"] = created_index
        return result
    except Exception:
        return error_result(FILE_ERROR, "创建分类时发生未知错误")


def refresh_index(
    notes_root: str | os.PathLike[str], category: str
) -> dict[str, Any]:
    """Compatibility alias for :func:`refresh_catalog`."""

    return refresh_catalog(notes_root, category)
