"""douyin-notes 命令行入口：和 Web 版共用同一套抓流 / 转写 / 落库链路。

用法（在仓库根目录运行）：
    py -3 -m scripts.run "<分享文本>" --category AI

与 Web 的唯一差别是没有任务队列和 SSE：命令跑完即返回，进度打到 stderr 与 logs/cli.log。
笔记写入同一个 SQLite，可选再导出一份 Markdown 到指定目录。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api import repo  # noqa: E402
from api.render import note_to_markdown, safe_filename  # noqa: E402
from api.runner import collect_tags, note_version_for  # noqa: E402
from db.migrate import connect, init_db, now_iso  # noqa: E402
from src.asr import apply_terms, load_term_rules  # noqa: E402
from src.asr.sensevoice import SenseVoiceEngine  # noqa: E402
from src.fetch.session import fetch_video_page_and_audio  # noqa: E402
from src.link_parser import extract_aweme_id  # noqa: E402
from src.summarizer import summarize_video_url  # noqa: E402

DEFAULT_DB = REPO_ROOT / "data" / "app.db"
LOG_DIR = REPO_ROOT / "logs"
BUSY_STATUSES = ("queued", "running")


def _setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("douyin-notes-cli")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.FileHandler(LOG_DIR / "cli.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def _fail(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error_type": code, "message": message, **extra}


def _clip(text: str, limit: str | None, default: int = 6000) -> str:
    try:
        cap = int(limit) if limit else default
    except (TypeError, ValueError):
        cap = default
    text = text or ""
    return text[:cap] if cap > 0 else text


def _open_db(db_path: str | Path):
    path = Path(db_path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        init_db(str(path))
    return connect(str(path))


def _has_running_task(con) -> str | None:
    """Web 服务在跑任务时拒绝执行：两个 Playwright + 两个 SenseVoice 会互抢内存（ADR-0002）。"""

    placeholders = ",".join("?" for _ in BUSY_STATUSES)
    row = con.execute(
        f"SELECT id, status FROM task WHERE status IN ({placeholders}) LIMIT 1", BUSY_STATUSES
    ).fetchone()
    return None if row is None else f"{row['id']}（{row['status']}）"


def _resolve_category(con, category: str | None) -> tuple[int | None, dict[str, Any] | None]:
    """--category 传名字；库里没有就建一个，没传就落到排序第一的分类。"""

    if category:
        name = str(category).strip()
        row = con.execute("SELECT id FROM category WHERE name = ?", (name,)).fetchone()
        if row:
            return int(row["id"]), None
        created = repo.create_category(con, name)
        if not created.get("ok"):
            return None, _fail(created["code"], created["message"])
        return int(created["id"]), None

    row = con.execute("SELECT id FROM category ORDER BY sort_order, name LIMIT 1").fetchone()
    if row is None:
        return None, _fail("no_category", "库里一个分类都没有，请先用 --category 指定")
    return int(row["id"]), None


def _record_cli_task(
    con,
    *,
    task_id: str,
    share_text: str,
    aweme_id: str,
    note_id: str | None,
    category_id: int | None,
    status: str,
    started_at: str,
    duration_ms: int,
    error_code: str | None = None,
    error_message: str | None = None,
    probes: list[dict[str, Any]] | None = None,
) -> None:
    """把这次命令行执行写成一条**已结束**的 task 行，网页的任务列表才看得到历史。

    直接插入终态（不走 queued），避免被 Web 的任务执行器抢走；探针挂在这条 task 上，
    网页的抓取探针面板同样能看到。``kind`` 只能是 create/resummarize/refetch（schema 有 CHECK），
    所以沿用 ``create``，靠 id 前缀 ``cli_`` 区分来源。
    """

    stamp = now_iso()
    con.execute(
        "INSERT INTO task (id, kind, share_text, aweme_id, note_id, category_id, status,"
        " stage, progress, error_code, error_message, queued_at, started_at, finished_at,"
        " duration_ms, source) VALUES (?, 'create', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cli')",
        (
            task_id,
            share_text[:500],
            aweme_id,
            note_id,
            category_id,
            status,
            # stage 只允许 queued/parse_link/.../done（schema 有 CHECK），失败就停在抓取那段
            "done" if status == "succeeded" else "fetch_meta",
            100 if status == "succeeded" else 0,
            error_code,
            error_message,
            started_at,
            started_at,
            stamp,
            duration_ms,
        ),
    )
    con.commit()
    if probes:
        repo.record_probes(con, task_id, probes)


def process(
    share_text: str,
    category: str | None = None,
    *,
    db_path: str | Path | None = None,
    export_dir: str | Path | None = None,
    no_asr: bool = False,
    no_summary: bool = False,
    keep_audio: bool = False,
    headless: bool = True,
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """跑完整条链路，返回结构化结果；任何一步失败都转成 ``{ok: False, error_type}``。"""

    logger = _setup_logging()
    started = time.perf_counter()
    task_id = f"cli_{uuid4().hex[:12]}"
    started_at = now_iso()
    con = None
    try:
        aweme_id = extract_aweme_id(share_text)
        if not isinstance(aweme_id, str):
            return _fail("invalid_url", str(aweme_id.get("message") or "链接无法解析"))

        con = _open_db(db_path or DEFAULT_DB)

        busy = _has_running_task(con)
        if busy:
            return _fail("busy", f"Web 端正在跑任务 {busy}，等它跑完再执行命令行")

        existing = repo.find_live_note_by_aweme(con, aweme_id)
        if existing:
            return {
                "ok": False,
                "duplicate": True,
                "aweme_id": aweme_id,
                "note_id": existing["id"],
                "message": "该视频已有笔记（库里存在同作品笔记）",
            }

        category_id, error = _resolve_category(con, category)
        if error:
            return error
        settings = repo.settings_map(con)

        # 1) 一次浏览器会话：元数据 + 页面文本 + 音频
        logger.info("开始抓取：%s", aweme_id)
        session = fetch_video_page_and_audio(
            aweme_id,
            cookies_path=settings.get("cookies_path") or "",
            ffmpeg_path=settings.get("ffmpeg_path") or "ffmpeg",
            out_dir=LOG_DIR / "fetch",
            keep_audio=True,
            headless=headless,
            timeout_ms=timeout_ms,
        )
        probes = session.get("probes") or []
        if not session.get("ok"):
            _record_cli_task(
                con,
                task_id=task_id,
                share_text=share_text,
                aweme_id=aweme_id,
                note_id=None,
                category_id=category_id,
                status="failed",
                started_at=started_at,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error_code=str(session.get("error_type") or "browser_error"),
                error_message=str(session.get("message") or "浏览器抓取失败"),
                probes=probes,
            )
            return _fail(
                str(session.get("error_type") or "browser_error"),
                str(session.get("message") or "浏览器抓取失败"),
            )

        metadata = session.get("metadata") or {}
        page_text = session.get("page_text") or ""
        audio_path = session.get("audio_path") or ""
        logger.info("抓取完成：页面文本 %d 字，音频 %s", len(page_text), audio_path or "无")

        # 2) 转写（SenseVoice + 术语替换），失败重试一次
        transcript_raw = ""
        transcript = ""
        asr_meta = {"engine": "", "model": "", "asr_ms": 0}
        degraded: list[str] = []
        if not page_text:
            degraded.append("page_text")

        if no_asr:
            degraded.append("transcript")
        elif not audio_path:
            degraded.append("transcript")
            logger.warning("未拦到音频流，跳过转写")
        else:
            engine = SenseVoiceEngine(
                settings.get("asr_model_dir") or "",
                settings.get("vad_model_path") or None,
                ffmpeg_path=settings.get("ffmpeg_path") or "ffmpeg",
            )
            result = engine.transcribe(audio_path)
            if not result.get("ok"):
                logger.warning("转写失败，重试一次：%s", result.get("message"))
                result = engine.transcribe(audio_path)
            if result.get("ok"):
                transcript_raw = result.get("text") or ""
                rules = load_term_rules(con)
                transcript, hits = apply_terms(transcript_raw, rules)
                asr_meta = {
                    "engine": result.get("engine") or "",
                    "model": result.get("model") or "",
                    "asr_ms": int(result.get("elapsed_ms") or 0),
                }
                if hits:
                    repo.bump_term_hits(con, hits)
                logger.info(
                    "转写完成：%d 字 / %s 段 / %s ms",
                    len(transcript),
                    result.get("segments"),
                    asr_meta["asr_ms"],
                )
            else:
                degraded.append("transcript")
                logger.warning("转写两次均失败：%s", result.get("message"))

        # 3) AI 要点：配置取自库里的 llm_profile，active 那条
        summary: list[str] = []
        profile = repo.active_llm_profile(con)
        if no_summary:
            degraded.append("summary")
        elif not profile:
            degraded.append("summary")
            logger.warning("未配置大模型，跳过 AI 要点")
        elif not (page_text or transcript):
            degraded.append("summary")
        else:
            points = summarize_video_url(
                metadata.get("source_url") or f"https://www.douyin.com/video/{aweme_id}",
                _clip(page_text, settings.get("page_text_prompt_limit")),
                transcript=_clip(transcript, settings.get("transcript_prompt_limit")),
                api_key=profile.get("api_key"),
                base_url=profile.get("base_url") or None,
                model=profile.get("model"),
                timeout=float(profile.get("timeout_s") or 60),
            )
            if isinstance(points, list) and points:
                summary = points
                logger.info("AI 要点 %d 条", len(points))
            else:
                degraded.append("summary")
                message = points.get("message") if isinstance(points, dict) else "未知原因"
                logger.warning("AI 要点失败：%s", message)

        # 4) 落库
        version = note_version_for(page_text=page_text, transcript=transcript, summary=summary)
        stored_aweme = repo.upsert_aweme(
            con, {**metadata, "aweme_id": aweme_id}, audio_url=session.get("audio_url") or ""
        )
        note_id = repo.insert_note(
            con,
            aweme_id=stored_aweme,
            category_id=int(category_id),
            title=str(metadata.get("title") or aweme_id)[:200],
            note_version=version,
            summary_points=summary,
            page_text=page_text,
            transcript=transcript,
            transcript_raw=transcript_raw,
            asr_engine=asr_meta["engine"],
            asr_model=asr_meta["model"],
            asr_ms=asr_meta["asr_ms"],
            degraded_reason=",".join(degraded) if degraded else None,
            # task 行在最后才写（终态直插，避免被 Web 队列抢），这里先留空、稍后回填
            task_id=None,
            tags=collect_tags(metadata),
            audio_path=audio_path if keep_audio else "",
        )
        note = repo.get_note(con, note_id)

        # 5) 记一条终态 task（网页任务列表可见），探针挂到它上面，再把笔记回指过去
        duration_ms = int((time.perf_counter() - started) * 1000)
        _record_cli_task(
            con,
            task_id=task_id,
            share_text=share_text,
            aweme_id=aweme_id,
            note_id=note_id,
            category_id=int(category_id),
            status="succeeded",
            started_at=started_at,
            duration_ms=duration_ms,
            probes=probes,
        )
        con.execute("UPDATE note SET created_by_task = ? WHERE id = ?", (task_id, note_id))
        con.commit()

        # 6) 用完删音频（默认不留）
        if audio_path and not keep_audio:
            Path(audio_path).unlink(missing_ok=True)

        # 7) 可选导出 Markdown
        export_path = ""
        if export_dir and note:
            target_dir = Path(export_dir).expanduser()
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"{safe_filename(note['title'])}.md"
            target.write_text(note_to_markdown(note), encoding="utf-8")
            export_path = str(target)

        elapsed = round(time.perf_counter() - started, 1)
        logger.info("完成：note_id=%s 版本=%s 耗时=%ss", note_id, version, elapsed)
        return {
            "ok": True,
            "aweme_id": aweme_id,
            "note_id": note_id,
            "title": metadata.get("title"),
            "category": (note or {}).get("category_name"),
            "note_version": version,
            "degraded": degraded,
            "summary_count": len(summary),
            "page_text_chars": len(page_text),
            "transcript_chars": len(transcript),
            "timings": {**session.get("timings", {}), "total_s": elapsed},
            "export_path": export_path,
        }
    except Exception as exc:  # 命令行绝不向外抛栈
        logger.exception("运行发生未预期异常")
        return _fail("UNEXPECTED", str(exc))
    finally:
        if con is not None:
            con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把抖音分享链接转成学习笔记（写入同一 SQLite）")
    parser.add_argument("share_text", help="抖音分享文本（可含短链或标准链接）")
    parser.add_argument("--category", default=None, help="分类名，如 AI / 理财；不填落到排序第一的分类")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 路径，默认 data/app.db")
    parser.add_argument("--export-dir", default=None, help="额外导出一份 Markdown 到这个目录")
    parser.add_argument("--no-asr", action="store_true", help="跳过转写，只用页面文本")
    parser.add_argument("--no-summary", action="store_true", help="跳过 AI 要点")
    parser.add_argument("--keep-audio", action="store_true", help="保留抽出的音频")
    parser.add_argument("--headful", action="store_true", help="打开可见浏览器，便于排查抓取")
    args = parser.parse_args(argv)

    result = process(
        args.share_text,
        args.category,
        db_path=args.db,
        export_dir=args.export_dir,
        no_asr=args.no_asr,
        no_summary=args.no_summary,
        keep_audio=args.keep_audio,
        headless=not args.headful,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
