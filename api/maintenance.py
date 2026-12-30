"""维护型操作：拿当前术语表重刷已有笔记的文字稿。

为什么要单独一层：`apply_terms` 属于 `src.asr`（领域实现），而重刷要写库、要留修订，
属于「应用层编排」，两边都不该互相 import。所以放在这里，由 API 与我们自己的脚本调用。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from src.asr.terms import apply_terms, load_term_rules

from . import repo


def replay_terms(
    con: sqlite3.Connection,
    *,
    note_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """把 `transcript_raw` 按当前启用的规则重新替换一遍。

    - `note_id` 为空时处理全库（只处理未删除、且确实存了 raw 的笔记）。
    - 只在文字稿真的变了时才写库 + 记一版修订，避免刷出几十条空修订。
    """

    rules = load_term_rules(con)
    if note_id:
        targets = [note_id] if repo.get_note(con, note_id) else []
    else:
        targets = [
            row["id"]
            for row in con.execute(
                "SELECT id FROM note WHERE deleted_at IS NULL ORDER BY created_at DESC"
            )
        ]

    changed_notes: list[dict[str, Any]] = []
    total_hits: dict[str, int] = {}
    for current_id in targets:
        note = repo.get_note(con, current_id)
        if note is None:
            continue
        material = note.get("material") or {}
        raw = material.get("transcript_raw") or ""
        if not raw:
            continue
        after, hits = apply_terms(raw, rules)
        for wrong, count in hits.items():
            total_hits[wrong] = total_hits.get(wrong, 0) + count
        if after == (material.get("transcript") or ""):
            continue
        changed_notes.append({"note_id": current_id, "changed": len(after) - len(material.get("transcript") or "")})
        if dry_run:
            continue
        con.execute(
            "UPDATE note_material SET transcript = ? WHERE note_id = ?", (after, current_id)
        )
        con.commit()
        fresh = repo.get_note(con, current_id)
        if fresh:
            repo.add_revision(con, fresh, changed_fields=["transcript"], author="replay-terms")

    if not dry_run:
        repo.bump_term_hits(con, total_hits)
    return {
        "dry_run": dry_run,
        "scanned": len(targets),
        "changed": len(changed_notes),
        "notes": changed_notes,
        "hits": total_hits,
    }
