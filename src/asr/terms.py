"""术语替换表：把转写里稳定出现的错听词映射回正确术语。

规则语义（与 ``term_map`` 表一致）：
- ``is_regex=1``：按「词边界 + 忽略大小写」处理，即 ``(?<![A-Za-z])wrong(?![A-Za-z])``，
  用于 TOLKEN / PROMT 这类拉丁词，避免把 ``tokenizer`` 里的片段也改掉。
- ``is_regex=0``：字面替换，用于中文短语。
- ``enabled=0``：不进规则集（中文短词误伤风险高，默认关着，看过实际笔记再逐条开）。
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Iterable, Mapping


def load_term_rules(con: sqlite3.Connection | None, *, include_disabled: bool = False) -> list[dict[str, Any]]:
    """从 ``term_map`` 读出规则；没有数据库时返回空列表（降级为不改写）。"""

    if con is None:
        return []
    clause = "" if include_disabled else " WHERE enabled = 1"
    try:
        rows = con.execute(
            "SELECT id, wrong, right, is_regex, enabled FROM term_map" + clause + " ORDER BY id"
        ).fetchall()
    except sqlite3.Error:
        return []
    rules: list[dict[str, Any]] = []
    for row in rows:
        if hasattr(row, "keys"):
            rules.append(
                {
                    "id": row["id"],
                    "wrong": row["wrong"],
                    "right": row["right"],
                    "is_regex": bool(row["is_regex"]),
                    "enabled": bool(row["enabled"]),
                }
            )
        else:  # 普通 tuple（例如测试里手写的连接）
            rules.append(
                {
                    "id": row[0],
                    "wrong": row[1],
                    "right": row[2],
                    "is_regex": bool(row[3]),
                    "enabled": bool(row[4]),
                }
            )
    return rules


def _pattern(rule: Mapping[str, Any]) -> re.Pattern[str] | None:
    wrong = rule.get("wrong")
    if not isinstance(wrong, str) or not wrong:
        return None
    if rule.get("is_regex"):
        escaped = re.escape(wrong)
        return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.IGNORECASE)
    return re.compile(re.escape(wrong))


def apply_terms(
    text: str,
    rules: Iterable[Mapping[str, Any]],
) -> tuple[str, dict[str, int]]:
    """返回 (替换后文本, 每条规则的命中次数)。命中次数用于回写 ``hit_count``。"""

    if not isinstance(text, str) or not text:
        return "", {}
    result = text
    hits: dict[str, int] = {}
    for rule in rules:
        if isinstance(rule, Mapping) and rule.get("enabled") is False:
            continue
        right = rule.get("right") if isinstance(rule, Mapping) else None
        if not isinstance(right, str):
            continue
        pattern = _pattern(rule)
        if pattern is None:
            continue
        result, count = pattern.subn(right, result)
        if count:
            hits[str(rule.get("wrong"))] = count
    return result, hits


def preview_terms(text: str, rules: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """设置页「预览」用：返回改前/改后与逐条命中，不落库。"""

    after, hits = apply_terms(text, rules)
    return {
        "before": text,
        "after": after,
        "hits": [{"wrong": wrong, "count": count} for wrong, count in hits.items()],
        "changed": after != text,
    }
