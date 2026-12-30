"""给已有笔记补/重跑 AI 要点（v1.1 的 resummarize 先以脚本形式存在）。

用法：
    py -3 scripts\resummarize.py                 # 全库缺要点的笔记都补一遍
    py -3 scripts\resummarize.py --note n_xxx    # 只补指定笔记
    py -3 scripts\resummarize.py --dry-run       # 只打印结果，不写库

为什么先做脚本：网页版首版端点里没有 resummarize，但「库里已有文字稿、后来才配好模型」
是最常见的补数据场景，脚本能立刻用；等接口上线再换成 POST /api/notes/{id}/resummarize。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api import repo  # noqa: E402
from api.runner import note_version_for  # noqa: E402
from db.migrate import now_iso  # noqa: E402
from src.summarizer import summarize_video_url  # noqa: E402


def _clip(text: str, limit: str | None, default: int = 6000) -> str:
    try:
        cap = int(limit) if limit else default
    except (TypeError, ValueError):
        cap = default
    return (text or "")[:cap] if cap > 0 else (text or "")


def resummarize(con, note_id: str, profile: dict, settings: dict, *, dry_run: bool) -> dict:
    note = repo.get_note(con, note_id)
    if note is None:
        return {"ok": False, "note_id": note_id, "message": "笔记不存在"}
    material = note.get("material") or {}
    page_text = material.get("page_text") or ""
    transcript = material.get("transcript") or ""
    if not (page_text or transcript):
        return {"ok": False, "note_id": note_id, "message": "没有可总结的材料"}

    points = summarize_video_url(
        note.get("source_url") or f"https://www.douyin.com/video/{note.get('aweme_id')}",
        _clip(page_text, settings.get("page_text_prompt_limit"), 8000),
        transcript=_clip(transcript, settings.get("transcript_prompt_limit")),
        api_key=profile.get("api_key"),
        base_url=profile.get("base_url") or None,
        model=profile.get("model"),
        timeout=float(profile.get("timeout_s") or 60),
    )
    if not isinstance(points, list) or not points:
        message = points.get("message") if isinstance(points, dict) else "未知原因"
        repo.record_llm_test(con, int(profile["id"]), ok=False, elapsed_ms=0, message=str(message))
        return {"ok": False, "note_id": note_id, "message": message}

    version = note_version_for(page_text=page_text, transcript=transcript, summary=points)
    if dry_run:
        return {"ok": True, "note_id": note_id, "dry_run": True, "points": points, "version": version}

    stamp = now_iso()
    before = note.get("summary_count") or 0
    con.execute(
        "UPDATE note SET summary_first = ?, summary_count = ?, has_summary = 1,"
        " note_version = ?, degraded_reason = NULL, updated_at = ? WHERE id = ?",
        (points[0][:200], len(points), version, stamp, note_id),
    )
    con.execute(
        "UPDATE note_material SET summary_points = ? WHERE note_id = ?",
        (__import__("json").dumps(points, ensure_ascii=False), note_id),
    )
    next_rev = con.execute(
        "SELECT coalesce(max(rev_no), 0) + 1 FROM note_revision WHERE note_id = ?", (note_id,)
    ).fetchone()[0]
    con.execute(
        "INSERT INTO note_revision (note_id, rev_no, content_md, changed_fields, author, created_at)"
        " VALUES (?, ?, ?, ?, 'resummarize', ?)",
        (note_id, next_rev, "\n".join(f"- {point}" for point in points),
         '["summary_points"]', stamp),
    )
    con.commit()
    repo.record_llm_test(con, int(profile["id"]), ok=True, elapsed_ms=0,
                         message=f"resummarize ok（{len(points)} 条）")
    return {"ok": True, "note_id": note_id, "points": points, "version": version,
            "summary_count_before": before}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="给已有笔记补 AI 要点")
    parser.add_argument("--note", default=None, help="指定 note_id；缺省则处理所有缺要点的笔记")
    parser.add_argument("--db", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    from db.migrate import resolve_db_path

    con = repo.get_connection(str(resolve_db_path(args.db)))
    settings = repo.settings_map(con)
    profile = repo.active_llm_profile(con)
    if not profile:
        print("没有启用的 llm_profile，先配置再跑")
        return 2
    print(f"使用配置：{profile['name']} / {profile['model']} / {profile.get('base_url') or '默认'}")

    if args.note:
        targets = [args.note]
    else:
        rows = con.execute(
            "SELECT id FROM note WHERE deleted_at IS NULL AND has_summary = 0 ORDER BY created_at DESC"
        ).fetchall()
        targets = [row["id"] for row in rows]
    if not targets:
        print("没有需要补要点的笔记")
        return 0

    failed = 0
    for note_id in targets:
        result = resummarize(con, note_id, profile, settings, dry_run=args.dry_run)
        if result["ok"]:
            print(f"[ok] {note_id} -> {result['version']}，{len(result['points'])} 条要点")
            for index, point in enumerate(result["points"], 1):
                print(f"   {index}. {point}")
        else:
            failed += 1
            print(f"[fail] {note_id}: {result['message']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
