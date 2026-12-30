"""Find existing notes by scanning the ``notes/`` tree for aweme IDs."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from .errors import FILE_ERROR, INVALID_AWEME_ID, error_result


_AWEME_ID_RE = re.compile(r"^[0-9]+$")


def _validate_inputs(aweme_id: Any, notes_root: Any) -> dict[str, Any] | None:
    if not isinstance(aweme_id, str) or not _AWEME_ID_RE.fullmatch(aweme_id):
        return error_result(INVALID_AWEME_ID, "作品 ID 必须是非空数字串")
    if not isinstance(notes_root, (str, os.PathLike)):
        return error_result(FILE_ERROR, "notes_root 必须是有效路径")
    return None


def find_existing_note(
    aweme_id: str, notes_root: str | os.PathLike[str] = "notes"
) -> Path | None | dict[str, Any]:
    """Return the first matching ``<aweme_id>.md`` path, if one exists."""

    try:
        invalid = _validate_inputs(aweme_id, notes_root)
        if invalid:
            return invalid

        root = Path(notes_root)
        if not root.exists():
            return None
        if not root.is_dir():
            return error_result(FILE_ERROR, "notes_root 不是目录")

        target_name = f"{aweme_id}.md"
        walk_errors: list[OSError] = []

        def record_error(error: OSError) -> None:
            walk_errors.append(error)

        for directory, dirnames, filenames in os.walk(root, onerror=record_error):
            dirnames.sort()
            if target_name in filenames:
                return Path(directory) / target_name
        if walk_errors:
            return error_result(FILE_ERROR, "扫描已有笔记时发生文件读取错误")
        return None
    except Exception:
        return error_result(FILE_ERROR, "判断重复笔记时发生未知文件错误")


def is_duplicate(
    aweme_id: str, notes_root: str | os.PathLike[str] = "notes"
) -> bool | dict[str, Any]:
    """Return whether any category already contains ``<aweme_id>.md``."""

    try:
        found = find_existing_note(aweme_id, notes_root)
        if isinstance(found, dict):
            return found
        return found is not None
    except Exception:
        return error_result(FILE_ERROR, "判断重复笔记时发生未知错误")
