"""任务执行器：单线程串行跑「分享文本 → 笔记」，阶段进度写 task_event 供 SSE 推送。

并发固定为 1（ADR-0002）：Playwright 抢内存、SenseVoice 吃 CPU，并行只会互相拖慢。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from db.migrate import connect, now_iso
from src.asr import apply_terms, load_term_rules
from src.asr.sensevoice import SenseVoiceEngine
from src.fetch.session import fetch_video_page_and_audio
from src.link_parser import extract_aweme_id
from src.summarizer import summarize_video_url

from . import repo

logger = logging.getLogger(__name__)

_HASHTAG_RE = re.compile(r"#([^#\r\n]+?)#")

STAGES = (
    ("parse_link", 5, "解析分享文本"),
    ("fetch_meta", 10, "打开视频页取元数据"),
    ("page_text", 30, "抓取页面文本"),
    ("transcript", 55, "拦截音频流并转写"),
    ("summary", 85, "大模型生成要点"),
    ("render", 97, "写入笔记库"),
)


def collect_tags(metadata: dict[str, Any]) -> list[str]:
    """自动标签：作品自带的 tags/hashtags 加上描述与标题里的 #话题。"""

    tags: list[str] = []
    for source in (metadata.get("tags"), metadata.get("hashtags")):
        if isinstance(source, list):
            for item in source:
                if isinstance(item, str) and item.strip():
                    name = item.strip().lstrip("#")
                    if name not in tags:
                        tags.append(name)
    for field in ("desc", "title"):
        value = metadata.get(field)
        if isinstance(value, str):
            for match in _HASHTAG_RE.finditer(value):
                name = match.group(1).strip().strip("#，。,.;；")
                if name and name not in tags:
                    tags.append(name)
    return tags[:12]


def _clip(text: str, limit: str | None, default: int = 6000) -> str:
    """按 app_setting 里的字符上限截断，避免长视频把 prompt 撑爆上下文。"""

    try:
        cap = int(limit) if limit else default
    except (TypeError, ValueError):
        cap = default
    text = text or ""
    return text[:cap] if cap > 0 else text


def note_version_for(*, page_text: str, transcript: str, summary: list[str]) -> str:
    """版本号只反映「这篇笔记里实际存在哪些材料」。

    v4.0 = 页面文本 + 文字稿 + AI 要点；v3.1 = 有页面文本；v3.0 = 只有文字稿；v2.0 = 仅元数据。
    缺材料由 degraded_reason 单独记录，不再把版本号降到 v2.0。
    """

    if page_text and transcript and summary:
        return "v4.0"
    if page_text or transcript:
        return "v3.1" if page_text else "v3.0"
    return "v2.0"


class TaskRunner:
    def __init__(self, db_path: str | None = None, poll_interval: float = 1.0) -> None:
        self.db_path = db_path
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._engine: SenseVoiceEngine | None = None

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="douyin-task-runner", daemon=True)
        self._thread.start()
        logger.info("任务执行器已启动（单线程）")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        con = repo.get_connection(self.db_path)
        try:
            repo.mark_interrupted(con)
        except Exception:
            logger.exception("启动时改判 interrupted 失败")
        while not self._stop.is_set():
            try:
                task = repo.claim_next_task(con)
            except Exception:
                logger.exception("取任务失败")
                task = None
            if task is None:
                time.sleep(self.poll_interval)
                continue
            try:
                self._run_task(con, task)
            except Exception:
                logger.exception("任务执行未预期异常")
                repo.add_event(con, task["id"], "error", message="任务执行未预期异常")
                repo.finish_task(con, task["id"], "failed", error_code="INTERNAL",
                                 error_message="任务执行未预期异常")
        con.close()

    # ---------------------------------------------------------------- 单任务
    def _emit(self, con, task_id: str, stage: str, progress: int, message: str) -> None:
        repo.update_task(con, task_id, stage=stage, progress=progress)
        repo.add_event(con, task_id, "stage", stage=stage, message=message,
                       payload={"progress": progress})

    def _run_task(self, con, task: dict[str, Any]) -> None:
        if task.get("kind") == "resummarize":
            self._run_resummarize(con, task)
            return
        task_id = task["id"]
        settings = repo.settings_map(con)
        share_text = task.get("share_text") or ""

        # 1) 解析作品 ID
        self._emit(con, task_id, "parse_link", 5, "解析分享文本")
        aweme_id = extract_aweme_id(share_text)
        if not isinstance(aweme_id, str):
            self._fail(con, task_id, "invalid_url", str(aweme_id.get("message") or "链接无法解析"))
            return
        repo.update_task(con, task_id, aweme_id=aweme_id)

        # 2) 判重（DB 里已有同一作品就停）
        existing = repo.find_live_note_by_aweme(con, aweme_id)
        if existing:
            repo.add_event(con, task_id, "error", message="该视频已生成过笔记",
                           payload={"note_id": existing["id"]})
            repo.finish_task(con, task_id, "failed", note_id=existing["id"],
                             error_code="DUPLICATE", error_message="该视频已生成过笔记")
            return

        # 3) 一次浏览器会话：元数据 + 页面文本 + 音频流
        self._emit(con, task_id, "fetch_meta", 10, "打开视频页取元数据")
        session = fetch_video_page_and_audio(
            aweme_id,
            cookies_path=settings.get("cookies_path") or "",
            ffmpeg_path=settings.get("ffmpeg_path") or "ffmpeg",
            out_dir=settings.get("keep_audio") == "1" and settings.get("export_dir") or None,
            keep_audio=settings.get("keep_audio") == "1",
            timeout_ms=60000,
        )
        repo.record_probes(con, task_id, session.get("probes") or [])
        if not session.get("ok"):
            self._fail(con, task_id, str(session.get("error_type") or "browser_error"),
                       str(session.get("message") or "浏览器抓取失败"))
            return

        metadata = session.get("metadata") or {}
        page_text = session.get("page_text") or ""
        audio_path = session.get("audio_path") or ""
        self._emit(con, task_id, "page_text", 55 if page_text else 30,
                   f"页面文本 {len(page_text)} 字" if page_text else "未取到页面文本，继续")
        if not page_text:
            repo.add_event(con, task_id, "degrade", stage="page_text",
                           message="未取到页面文本，笔记将缺少页面信息")

        # 4) 转写（SenseVoice + 术语替换）
        transcript_raw = ""
        transcript = ""
        asr_meta = {"engine": "", "model": "", "asr_ms": 0}
        if audio_path:
            self._emit(con, task_id, "transcript", 60, "正在转写音频")
            engine = self._sensevoice(settings)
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
                repo.add_event(con, task_id, "partial", stage="transcript",
                               message=f"文字稿 {len(transcript)} 字 / {result.get('segments')} 段",
                               payload={"chars": len(transcript), "terms": hits})
                if hits:
                    self._bump_term_hits(con, hits)
            else:
                message = str(result.get("message") or "转写失败")
                repo.add_event(con, task_id, "degrade", stage="transcript",
                               message=f"转写失败，已重试一次仍失败：{message}")
                result_retry = engine.transcribe(audio_path)
                if result_retry.get("ok"):
                    transcript_raw = result_retry.get("text") or ""
                    rules = load_term_rules(con)
                    transcript, hits = apply_terms(transcript_raw, rules)
                    asr_meta = {
                        "engine": result_retry.get("engine") or "",
                        "model": result_retry.get("model") or "",
                        "asr_ms": int(result_retry.get("elapsed_ms") or 0),
                    }
                    if hits:
                        self._bump_term_hits(con, hits)
        else:
            repo.add_event(con, task_id, "degrade", stage="transcript",
                           message="未拦到音频流，跳过转写")

        # 5) AI 要点
        summary: list[str] = []
        profile = repo.active_llm_profile(con)
        if not profile:
            repo.add_event(con, task_id, "degrade", stage="summary",
                           message="未配置大模型，跳过 AI 要点")
        elif not (page_text or transcript):
            repo.add_event(con, task_id, "degrade", stage="summary",
                           message="没有可总结的材料，跳过 AI 要点")
        else:
            self._emit(con, task_id, "summary", 85, "大模型生成要点")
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
            else:
                repo.add_event(con, task_id, "degrade", stage="summary",
                               message=f"AI 要点生成失败：{(points or {}).get('message', '未知原因')}")

        # 6) 落库
        self._emit(con, task_id, "render", 97, "写入笔记库")
        version = note_version_for(page_text=page_text, transcript=transcript, summary=summary)
        degraded = [name for name, ok in (("page_text", bool(page_text)),
                                          ("transcript", bool(transcript)),
                                          ("summary", bool(summary))) if not ok]
        degraded_reason = ",".join(degraded) if degraded else None
        aweme_id = repo.upsert_aweme(con, {**metadata, "aweme_id": aweme_id},
                                     audio_url=session.get("audio_url") or "")
        category_id = task.get("category_id") or self._default_category(con)
        note_id = repo.insert_note(
            con,
            aweme_id=aweme_id,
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
            degraded_reason=degraded_reason,
            task_id=task_id,
            tags=collect_tags(metadata),
            audio_path=audio_path if settings.get("keep_audio") == "1" else "",
        )
        timing = session.get("timings") or {}
        repo.finish_task(con, task_id, "succeeded", note_id=note_id)
        repo.add_event(
            con,
            task_id,
            "done",
            stage="done",
            message=f"笔记已生成：{metadata.get('title') or aweme_id}",
            payload={
                "note_id": note_id,
                "note_version": version,
                "degraded": degraded,
                "timings": timing,
            },
        )

    def _run_resummarize(self, con, task: dict[str, Any]) -> None:
        """重跑 AI 要点：不动抓取与转写，只拿库里已有的材料重问一次模型。"""

        task_id = task["id"]
        settings = repo.settings_map(con)
        note_id = task.get("note_id")
        note = repo.get_note(con, note_id) if note_id else None
        if note is None:
            self._fail(con, task_id, "not_found", "笔记不存在或已删除")
            return

        material = note.get("material") or {}
        page_text = material.get("page_text") or ""
        transcript = material.get("transcript") or ""
        if not (page_text or transcript):
            self._fail(con, task_id, "no_material", "这篇笔记没有页面文本也没有文字稿")
            return

        profile = repo.active_llm_profile(con)
        if not profile:
            self._fail(con, task_id, "llm_not_configured", "未配置大模型，无法重跑要点")
            return

        self._emit(con, task_id, "summary", 20, "大模型重新生成要点")
        started = time.time()
        points = summarize_video_url(
            note.get("source_url") or f"https://www.douyin.com/video/{note.get('aweme_id')}",
            _clip(page_text, settings.get("page_text_prompt_limit"), 8000),
            transcript=_clip(transcript, settings.get("transcript_prompt_limit")),
            api_key=profile.get("api_key"),
            base_url=profile.get("base_url") or None,
            model=profile.get("model"),
            timeout=float(profile.get("timeout_s") or 60),
        )
        elapsed_ms = int((time.time() - started) * 1000)
        if not isinstance(points, list) or not points:
            message = points.get("message") if isinstance(points, dict) else "未知原因"
            repo.record_llm_test(con, int(profile["id"]), ok=False, elapsed_ms=elapsed_ms,
                                 message=str(message))
            self._fail(con, task_id, "summary_failed", f"AI 要点生成失败：{message}")
            return

        self._emit(con, task_id, "render", 90, "写回笔记与修订")
        version = note_version_for(page_text=page_text, transcript=transcript, summary=points)
        stamp = now_iso()
        con.execute(
            "UPDATE note SET summary_first = ?, summary_count = ?, has_summary = 1,"
            " note_version = ?, degraded_reason = NULL, updated_at = ? WHERE id = ?",
            (points[0][:200], len(points), version, stamp, note_id),
        )
        con.execute(
            "UPDATE note_material SET summary_points = ? WHERE note_id = ?",
            (json.dumps(points, ensure_ascii=False), note_id),
        )
        con.commit()
        fresh = repo.get_note(con, note_id)
        if fresh:
            repo.add_revision(con, fresh, changed_fields=["summary_points"], author="resummarize")
        repo.record_llm_test(con, int(profile["id"]), ok=True, elapsed_ms=elapsed_ms,
                             message=f"resummarize ok（{len(points)} 条）")
        repo.finish_task(con, task_id, "succeeded", note_id=note_id)
        repo.add_event(con, task_id, "done", stage="done",
                       message=f"要点已重跑：{len(points)} 条",
                       payload={"note_id": note_id, "note_version": version,
                                "points": len(points)})

    def _sensevoice(self, settings: dict[str, str]) -> SenseVoiceEngine:
        if self._engine is None:
            self._engine = SenseVoiceEngine(
                settings.get("asr_model_dir") or "",
                settings.get("vad_model_path") or None,
                ffmpeg_path=settings.get("ffmpeg_path") or "ffmpeg",
            )
        return self._engine

    def _default_category(self, con) -> int:
        row = con.execute("SELECT id FROM category ORDER BY sort_order LIMIT 1").fetchone()
        return int(row["id"]) if row else 1

    def _bump_term_hits(self, con, hits: dict[str, int]) -> None:
        repo.bump_term_hits(con, hits)

    def _fail(self, con, task_id: str, code: str, message: str) -> None:
        repo.add_event(con, task_id, "error", message=message, payload={"code": code})
        repo.finish_task(con, task_id, "failed", error_code=code, error_message=message)


__all__ = ["TaskRunner", "STAGES", "collect_tags", "note_version_for"]