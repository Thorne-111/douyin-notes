"""Flask 应用：JSON API + SSE + 托管前端构建产物。

启动：
    py -3 -m api.app            # http://127.0.0.1:5178
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import mimetypes
import os
from pathlib import Path
import shutil
import sys
import time
import zipfile
from typing import Any
from urllib.parse import quote

from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

from db.migrate import SCHEMA_VERSION, connect, init_db, now_iso, resolve_db_path
from src.asr.sensevoice import SenseVoiceEngine
from src.fetch.session import load_cookies
from src.link_parser import extract_aweme_id
from src.summarizer import summarize_text
from src.asr.terms import load_term_rules, preview_terms as preview_term_rules

from . import repo
from .maintenance import replay_terms
from .render import (
    library_index,
    note_to_markdown,
    note_to_wiki_markdown,
    parse_note_markdown,
    safe_filename,
    unified_diff,
    wiki_filename,
)
from .runner import TaskRunner

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIST = REPO_ROOT / "web" / "dist"
_SSE_POLL_SECONDS = 0.35
_SSE_KEEPALIVE_SECONDS = 15.0
# 历史任务列表的过滤枚举，和 schema 里的 CHECK 保持一致
_TASK_STATUSES = {"queued", "running", "succeeded", "failed", "canceled", "interrupted"}
_TASK_SOURCES = {"web", "cli"}


def ok(data=None, status: int = 200):
    return jsonify({"ok": True, "data": data}), status


def fail(code: str, message: str, status: int = 400, detail: dict | None = None):
    return jsonify({"ok": False, "error": {"code": code, "message": message, "detail": detail or {}}}), status


def create_app(db_path: str | None = None, *, start_runner: bool = True) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["DB_PATH"] = str(resolve_db_path(db_path))
    init_db(app.config["DB_PATH"])

    runner = TaskRunner(app.config["DB_PATH"])
    app.config["RUNNER"] = runner
    if start_runner:
        runner.start()

    def con():
        return repo.get_connection(app.config["DB_PATH"])

    # ------------------------------------------------------------------ 任务
    @app.post("/api/tasks")
    def create_task():
        payload = request.get_json(silent=True) or {}
        share_text = str(payload.get("share_text") or "").strip()
        if not share_text:
            return fail("invalid_input", "分享文本不能为空")
        aweme_id = extract_aweme_id(share_text)
        if not isinstance(aweme_id, str):
            return fail("invalid_url", str(aweme_id.get("message") or "链接无法解析"))

        category_id = payload.get("category_id")
        if category_id is not None and not isinstance(category_id, int):
            return fail("invalid_input", "category_id 必须是整数")

        connection = con()
        try:
            existing = repo.find_live_note_by_aweme(connection, aweme_id)
            if existing:
                return fail("DUPLICATE", "该视频已生成过笔记", 409,
                            {"note_id": existing["id"], "title": existing["title"]})
            running = repo.running_or_queued_by_aweme(connection, aweme_id)
            if running:
                return fail("DUPLICATE", "该视频已有任务在排队或执行中", 409,
                            {"task_id": running["id"]})
            if category_id is None:
                row = connection.execute(
                    "SELECT id FROM category ORDER BY sort_order LIMIT 1"
                ).fetchone()
                category_id = int(row["id"]) if row else 1
            task = repo.create_task(
                connection, share_text=share_text, category_id=category_id, aweme_id=aweme_id
            )
        finally:
            connection.close()
        return ok({"task_id": task["id"], "aweme_id": aweme_id, "status": task["status"]}, 201)

    @app.get("/api/tasks")
    def list_tasks():
        status = str(request.args.get("status") or "").strip() or None
        source = str(request.args.get("source") or "").strip() or None
        kind = str(request.args.get("kind") or "").strip() or None
        if status and status not in _TASK_STATUSES:
            return fail("invalid_input", f"status 只能是 {'/'.join(sorted(_TASK_STATUSES))}")
        if source and source not in _TASK_SOURCES:
            return fail("invalid_input", "source 只能是 web / cli")
        try:
            limit = max(1, min(100, int(request.args.get("limit") or 20)))
        except ValueError:
            return fail("invalid_input", "limit 必须是整数")
        try:
            page = int(request.args.get("page") or 1)
        except ValueError:
            return fail("invalid_input", "page 必须是整数")
        if page < 1:
            return fail("invalid_input", "page 从 1 开始")

        connection = con()
        try:
            data = repo.list_tasks(
                connection, status=status, source=source, kind=kind,
                limit=limit, offset=(page - 1) * limit,
            )
        finally:
            connection.close()
        return ok({**data, "page": page})

    @app.get("/api/tasks/<task_id>")
    def get_task(task_id: str):
        connection = con()
        try:
            task = repo.get_task(connection, task_id)
            if task is None:
                return fail("not_found", "任务不存在", 404)
            task["events"] = repo.list_events(connection, task_id, limit=50)
        finally:
            connection.close()
        return ok(task)

    @app.get("/api/tasks/<task_id>/events")
    def task_events(task_id: str):
        try:
            last_id = int(request.headers.get("Last-Event-ID") or request.args.get("last_event_id") or 0)
        except ValueError:
            last_id = 0

        connection = con()
        if repo.get_task(connection, task_id) is None:
            connection.close()
            return fail("not_found", "任务不存在", 404)

        def stream():
            nonlocal last_id
            idle = 0.0
            try:
                while True:
                    events = repo.list_events(connection, task_id, after_id=last_id)
                    if events:
                        idle = 0.0
                        for event in events:
                            last_id = event["id"]
                            payload = {
                                "task_id": task_id,
                                "stage": event.get("stage"),
                                "message": event.get("message") or "",
                                "ts": event.get("created_at"),
                                **event.get("payload", {}),
                            }
                            yield f"id: {event['id']}\nevent: {event['type']}\n" \
                                  f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                            if event["type"] in {"done", "error"}:
                                return
                    else:
                        time.sleep(_SSE_POLL_SECONDS)
                        idle += _SSE_POLL_SECONDS
                        if idle >= _SSE_KEEPALIVE_SECONDS:
                            idle = 0.0
                            yield "event: heartbeat\ndata: {}\n\n"
                    task = repo.get_task(connection, task_id)
                    if task and task["status"] in {"succeeded", "failed", "canceled", "interrupted"}:
                        remaining = repo.list_events(connection, task_id, after_id=last_id)
                        if not remaining:
                            return
            finally:
                connection.close()

        return Response(
            stream_with_context(stream()),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                     "Connection": "keep-alive"},
        )

    # ------------------------------------------------------------------ 笔记
    @app.get("/api/notes")
    def list_notes():
        query = str(request.args.get("q") or "").strip()
        category_id = request.args.get("category_id")
        tag = str(request.args.get("tag") or "").strip()
        try:
            limit = min(max(int(request.args.get("limit", 20)), 1), 100)
            page = max(int(request.args.get("page", 1)), 1)
        except ValueError:
            return fail("invalid_input", "limit/page 必须是整数")
        connection = con()
        try:
            result = repo.list_notes(
                connection,
                query=query,
                category_id=int(category_id) if category_id else None,
                tag=tag,
                limit=limit,
                page=page,
            )
            result["facets"] = {"categories": repo.list_categories(connection),
                                "tags": repo.list_tags(connection)[:30]}
        finally:
            connection.close()
        return ok(result)

    @app.get("/api/notes/<note_id>")
    def get_note(note_id: str):
        connection = con()
        try:
            note = repo.get_note(connection, note_id)
        finally:
            connection.close()
        if note is None:
            return fail("not_found", "笔记不存在", 404)
        return ok(note)

    @app.patch("/api/notes/<note_id>")
    def patch_note(note_id: str):
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            note = repo.update_note(connection, note_id, payload)
        finally:
            connection.close()
        if note is None:
            return fail("not_found", "笔记不存在", 404)
        return ok(note)

    @app.get("/api/notes/<note_id>/export.md")
    def export_note(note_id: str):
        # flavor=wiki → 带 YAML frontmatter、切掉评论区、文件名规整（给 LLM Wiki / Obsidian 用）
        wiki = str(request.args.get("flavor") or "").strip().lower() == "wiki"
        connection = con()
        try:
            note = repo.get_note(connection, note_id)
        finally:
            connection.close()
        if note is None:
            return fail("not_found", "笔记不存在", 404)
        if wiki:
            markdown = note_to_wiki_markdown(note)
            filename = wiki_filename(note)
        else:
            markdown = note_to_markdown(note)
            filename = f"{safe_filename(note['title'])}.md"
        return Response(
            markdown,
            mimetype="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
        )

    @app.get("/api/notes/<note_id>/revisions")
    def note_revisions(note_id: str):
        connection = con()
        try:
            if repo.get_note(connection, note_id) is None:
                return fail("not_found", "笔记不存在", 404)
            return ok(repo.list_revisions(connection, note_id))
        finally:
            connection.close()

    @app.get("/api/notes/<note_id>/revisions/<int:rev_no>")
    def note_revision(note_id: str, rev_no: int):
        connection = con()
        try:
            revision = repo.get_revision(connection, note_id, rev_no)
            current = repo.get_note(connection, note_id)
        finally:
            connection.close()
        if revision is None:
            return fail("not_found", "修订不存在", 404)
        if current is None:
            return fail("not_found", "笔记不存在", 404)
        revision["diff"] = unified_diff(
            revision["content_md"] or "",
            note_to_markdown(current),
            f"r{rev_no}",
            "现在",
        )
        return ok(revision)

    @app.post("/api/notes/<note_id>/revisions/<int:rev_no>/restore")
    def restore_note_revision(note_id: str, rev_no: int):
        connection = con()
        try:
            note = repo.restore_revision(connection, note_id, rev_no)
        finally:
            connection.close()
        if note is None:
            return fail("restore_failed", "这一版无法回滚（内容结构不完整或笔记不存在）", 400)
        return ok(note)

    @app.post("/api/notes/<note_id>/resummarize")
    def resummarize(note_id: str):
        connection = con()
        try:
            note = repo.get_note(connection, note_id)
            if note is None:
                return fail("not_found", "笔记不存在", 404)
            material = note.get("material") or {}
            if not (material.get("page_text") or material.get("transcript")):
                return fail("no_material", "这篇笔记没有页面文本也没有文字稿", 400)
            if repo.active_llm_profile(connection) is None:
                return fail("llm_not_configured", "先配置大模型再重跑要点", 400)
            busy = connection.execute(
                "SELECT id FROM task WHERE note_id = ? AND status IN ('queued','running') LIMIT 1",
                (note_id,),
            ).fetchone()
            if busy:
                return fail("DUPLICATE", "这篇笔记已有任务在排队或执行中", 409,
                            {"task_id": busy["id"]})
            task = repo.create_task(
                connection,
                share_text="",
                category_id=note["category_id"],
                kind="resummarize",
                aweme_id=note["aweme_id"],
                note_id=note_id,
            )
        finally:
            connection.close()
        return ok({"task_id": task["id"], "note_id": note_id, "status": task["status"]}, 201)

    @app.get("/api/export.zip")
    def export_library():
        """全库快照。默认按分类分目录 + 一份 INDEX.md；``flavor=wiki`` 换成知识库版。

        wiki 版：文件名 ``日期-短标题.md``、正文带 YAML frontmatter、**不生成 INDEX.md**
        （索引文件被当成资料 ingest 会白白烧 token 并长出一堆没用的页面）。
        """

        wiki = str(request.args.get("flavor") or "").strip().lower() == "wiki"
        connection = con()
        try:
            notes = repo.all_live_notes(connection)
        finally:
            connection.close()
        exported_at = now_iso()
        buffer = io.BytesIO()
        used: set[str] = set()
        for note in notes:
            folder = safe_filename(note.get("category_name") or "未分类", "未分类", 30)
            name = wiki_filename(note) if wiki else f"{safe_filename(note['title'])}.md"
            zip_path = f"notes/{folder}/{name}"
            if zip_path in used:
                zip_path = f"notes/{folder}/{name[:-3]}（{note['id'][-4:]}）.md"
            used.add(zip_path)
            note["zip_path"] = zip_path
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
            for note in notes:
                body = note_to_wiki_markdown(note) if wiki else note_to_markdown(note)
                bundle.writestr(note["zip_path"], body)
            if not wiki:
                bundle.writestr("INDEX.md", library_index(notes, exported_at))
        buffer.seek(0)
        stamp = exported_at[:19].replace(":", "").replace("-", "")
        tag = "douyin-notes-wiki" if wiki else "douyin-notes"
        return Response(
            buffer.getvalue(),
            mimetype="application/zip",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{tag}-{stamp}.zip')}",
                "X-Note-Count": str(len(notes)),
            },
        )

    # ------------------------------------------------------------------ 分类 / 配置 / 自检
    @app.get("/api/categories")
    def list_categories():
        connection = con()
        try:
            return ok(repo.list_categories(connection))
        finally:
            connection.close()

    @app.post("/api/categories")
    def create_category():
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            result = repo.create_category(
                connection, payload.get("name") or "", payload.get("color")
            )
        finally:
            connection.close()
        if not result.get("ok"):
            return fail(
                result["code"], result["message"], 409 if result["code"] == "conflict" else 400
            )
        return ok({"id": result["id"], "name": result["name"]}, 201)

    @app.patch("/api/categories/<int:category_id>")
    def update_category(category_id: int):
        payload = request.get_json(silent=True) or {}
        sort_order = payload.get("sort_order")
        if sort_order is not None and not isinstance(sort_order, int):
            return fail("invalid_input", "sort_order 必须是整数")
        connection = con()
        try:
            result = repo.update_category(
                connection,
                category_id,
                name=payload.get("name"),
                color=payload.get("color"),
                sort_order=sort_order,
            )
        finally:
            connection.close()
        if not result.get("ok"):
            status = {"not_found": 404, "conflict": 409}.get(result["code"], 400)
            return fail(result["code"], result["message"], status)
        return ok(result)

    @app.delete("/api/categories/<int:category_id>")
    def delete_category(category_id: int):
        connection = con()
        try:
            result = repo.delete_category(connection, category_id)
        finally:
            connection.close()
        if not result.get("ok"):
            status = {"not_found": 404, "conflict": 409}.get(result["code"], 400)
            return fail(result["code"], result["message"], status)
        return ok({"deleted": category_id})

    @app.get("/api/tags")
    def list_tags():
        query = str(request.args.get("q") or "").strip()
        connection = con()
        try:
            return ok(repo.list_tags(connection, query))
        finally:
            connection.close()

    @app.patch("/api/tags/<int:tag_id>")
    def rename_tag(tag_id: int):
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            result = repo.rename_tag(connection, tag_id, payload.get("name") or "")
        finally:
            connection.close()
        if not result.get("ok"):
            status = 404 if result.get("code") == "not_found" else 400
            return fail(result.get("code", "invalid_input"), result.get("message", "重命名失败"), status)
        return ok(result)

    @app.delete("/api/tags/<int:tag_id>")
    def delete_tag(tag_id: int):
        connection = con()
        try:
            removed = repo.delete_tag(connection, tag_id)
        finally:
            connection.close()
        if not removed:
            return fail("not_found", "标签不存在", 404)
        return ok({"deleted": tag_id})

    @app.get("/api/llm-profiles")
    def llm_profiles():
        connection = con()
        try:
            return ok(repo.list_llm_profiles(connection))
        finally:
            connection.close()

    @app.post("/api/llm-profiles")
    def create_llm_profile():
        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name") or "").strip()
        model = str(payload.get("model") or "").strip()
        api_key = str(payload.get("api_key") or "").strip()
        if not name or not model:
            return fail("invalid_input", "name 和 model 必填")
        connection = con()
        try:
            profile_id = repo.upsert_llm_profile(
                connection,
                name=name,
                model=model,
                api_key=api_key,
                base_url=str(payload.get("base_url") or "").strip(),
                temperature=float(payload.get("temperature") or 0.2),
                timeout_s=int(payload.get("timeout_s") or 60),
                is_active=bool(payload.get("is_active", False)),
            )
            items = repo.list_llm_profiles(connection)
        finally:
            connection.close()
        created = next((item for item in items if item["id"] == profile_id), None)
        return ok(created, 201)

    @app.patch("/api/llm-profiles/<int:profile_id>")
    def patch_llm_profile(profile_id: int):
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            updated = repo.update_llm_profile(connection, profile_id, payload)
            items = repo.list_llm_profiles(connection)
        finally:
            connection.close()
        if updated is None:
            return fail("not_found", "配置不存在", 404)
        item = next((entry for entry in items if entry["id"] == profile_id), None)
        return ok(item)

    @app.post("/api/llm-profiles/<int:profile_id>/activate")
    def activate_llm_profile(profile_id: int):
        connection = con()
        try:
            activated = repo.activate_llm_profile(connection, profile_id)
            items = repo.list_llm_profiles(connection)
        finally:
            connection.close()
        if activated is None:
            return fail("not_found", "配置不存在", 404)
        return ok(next((entry for entry in items if entry["id"] == profile_id), None))

    @app.delete("/api/llm-profiles/<int:profile_id>")
    def delete_llm_profile(profile_id: int):
        connection = con()
        try:
            removed = repo.delete_llm_profile(connection, profile_id)
        finally:
            connection.close()
        if not removed:
            return fail("not_found", "配置不存在", 404)
        return ok({"deleted": profile_id})

    @app.post("/api/llm-profiles/<int:profile_id>/test")
    def test_llm_profile(profile_id: int):
        """真发一次最小请求，验的是「key 能不能用」而不是配置表能不能写。"""

        connection = con()
        try:
            profile = repo.get_llm_profile(connection, profile_id)
        finally:
            connection.close()
        if profile is None:
            return fail("not_found", "配置不存在", 404)
        started = time.time()
        result = summarize_text(
            "这是一次连通性测试，请只回复 JSON 数组：[\"ok\"]",
            api_key=profile.get("api_key"),
            base_url=profile.get("base_url") or None,
            model=profile.get("model"),
            timeout=float(profile.get("timeout_s") or 60),
        )
        elapsed_ms = int((time.time() - started) * 1000)
        ok_flag = isinstance(result, list)
        message = "" if ok_flag else str((result or {}).get("message") or "未知原因")
        connection = con()
        try:
            repo.record_llm_test(connection, profile_id, ok=ok_flag, elapsed_ms=elapsed_ms,
                                 message=message)
        finally:
            connection.close()
        return ok({"ok": ok_flag, "elapsed_ms": elapsed_ms, "message": message})

    @app.get("/api/terms")
    def list_terms():
        connection = con()
        try:
            return ok(repo.list_terms(connection))
        finally:
            connection.close()

    @app.post("/api/terms")
    def create_term():
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            result = repo.create_term(
                connection,
                wrong=str(payload.get("wrong") or ""),
                right=str(payload.get("right") or ""),
                is_regex=bool(payload.get("is_regex", True)),
                enabled=bool(payload.get("enabled", True)),
            )
        finally:
            connection.close()
        if not result.get("ok"):
            status = 409 if result.get("code") == "conflict" else 400
            return fail(result.get("code", "invalid_input"), result.get("message", "新增失败"), status)
        return ok(result, 201)

    @app.patch("/api/terms/<int:term_id>")
    def patch_term(term_id: int):
        payload = request.get_json(silent=True) or {}
        connection = con()
        try:
            updated = repo.update_term(connection, term_id, payload)
        finally:
            connection.close()
        if updated is None:
            return fail("not_found", "规则不存在或改成重名了", 404)
        return ok(updated)

    @app.delete("/api/terms/<int:term_id>")
    def delete_term(term_id: int):
        connection = con()
        try:
            removed = repo.delete_term(connection, term_id)
        finally:
            connection.close()
        if not removed:
            return fail("not_found", "规则不存在", 404)
        return ok({"deleted": term_id})

    @app.post("/api/terms/preview")
    def preview_terms():
        """拿一段文字先看替换效果，不落库——改规则前先验，别把文字稿改坏。"""

        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text") or "")
        connection = con()
        try:
            rules = load_term_rules(connection)
        finally:
            connection.close()
        if not text.strip():
            return fail("invalid_input", "text 不能为空")
        return ok(preview_term_rules(text, rules))

    @app.post("/api/terms/replay")
    def replay_terms_endpoint():
        payload = request.get_json(silent=True) or {}
        note_id = payload.get("note_id") or None
        dry_run = bool(payload.get("dry_run", False))
        connection = con()
        try:
            if note_id and repo.get_note(connection, note_id) is None:
                return fail("not_found", "笔记不存在", 404)
            result = replay_terms(connection, note_id=note_id, dry_run=dry_run)
        finally:
            connection.close()
        return ok(result)

    @app.get("/api/settings")
    def get_settings():
        connection = con()
        try:
            settings = repo.settings_map(connection)
        finally:
            connection.close()
        for key in ("cookies_path", "asr_model_dir", "vad_model_path", "ffmpeg_path"):
            value = settings.get(key) or ""
            settings[f"{key}_exists"] = bool(value) and Path(value).exists()
        return ok(settings)

    EDITABLE_SETTINGS = {
        "cookies_path", "asr_model_dir", "vad_model_path", "ffmpeg_path", "export_dir",
        "keep_audio", "page_text_prompt_limit", "transcript_prompt_limit",
    }
    NUMERIC_SETTINGS = {"page_text_prompt_limit", "transcript_prompt_limit"}

    @app.patch("/api/settings")
    def patch_settings():
        payload = request.get_json(silent=True) or {}
        updates: dict[str, Any] = {}
        for key, value in payload.items():
            if key not in EDITABLE_SETTINGS:
                return fail("invalid_input", f"不支持修改的设置项：{key}")
            if key in NUMERIC_SETTINGS:
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    return fail("invalid_input", f"{key} 必须是整数")
                if number < 0:
                    return fail("invalid_input", f"{key} 不能为负")
                updates[key] = str(number)
            elif key == "keep_audio":
                updates[key] = "1" if str(value) in {"1", "true", "True", "on"} else "0"
            else:
                path = str(value or "").strip()
                if path and not Path(path).exists():
                    return fail("invalid_input", f"路径不存在：{path}")
                updates[key] = path
        connection = con()
        try:
            settings = repo.update_settings(connection, updates)
        finally:
            connection.close()
        return ok(settings)

    @app.get("/api/health")
    def health():
        connection = con()
        try:
            settings = repo.settings_map(connection)
            profile = repo.active_llm_profile(connection)
            queue = dict(connection.execute(
                "SELECT sum(status='running') AS running, sum(status='queued') AS queued FROM task"
            ).fetchone())
        finally:
            connection.close()

        cookies, cookie_error = load_cookies(settings.get("cookies_path"))
        engine = SenseVoiceEngine(settings.get("asr_model_dir") or "",
                                  settings.get("vad_model_path") or None,
                                  ffmpeg_path=settings.get("ffmpeg_path") or "ffmpeg")
        asr_check = engine.check()
        ffmpeg_path = settings.get("ffmpeg_path") or ""
        return ok({
            "app": {"version": "0.1.0", "db": app.config["DB_PATH"],
                    "schema_version": SCHEMA_VERSION},
            "ffmpeg": {"path": ffmpeg_path, "ok": bool(ffmpeg_path) and Path(ffmpeg_path).exists()},
            "cookies": {"path": settings.get("cookies_path") or "", "ok": not cookie_error,
                        "fields": len(cookies), "message": cookie_error},
            "asr": asr_check,
            "llm": {"configured": profile is not None,
                    "name": (profile or {}).get("name"),
                    "model": (profile or {}).get("model")},
            "queue": {"running": queue.get("running") or 0, "queued": queue.get("queued") or 0},
        })

    # ------------------------------------------------------------------ 前端
    @app.get("/")
    def index():
        if not (WEB_DIST / "index.html").exists():
            return Response(
                "前端尚未构建：先在 web/ 里执行 npm install && npm run build",
                mimetype="text/plain; charset=utf-8",
            )
        return send_from_directory(WEB_DIST, "index.html")

    @app.get("/<path:asset>")
    def static_asset(asset: str):
        if asset.startswith("api/"):
            return fail("not_found", "接口不存在", 404)
        target = WEB_DIST / asset
        if target.is_file():
            mimetype, _ = mimetypes.guess_type(str(target))
            return send_from_directory(WEB_DIST, asset, mimetype=mimetype)
        if (WEB_DIST / "index.html").exists():  # SPA 兜底路由
            return send_from_directory(WEB_DIST, "index.html")
        return fail("not_found", "资源不存在", 404)

    @app.errorhandler(404)
    def handle_404(_error):
        return fail("not_found", "接口不存在", 404)

    @app.errorhandler(500)
    def handle_500(_error):
        return fail("internal_error", "服务内部错误", 500)

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="douyin-notes Web 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5178)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = create_app(args.db)
    print(f"douyin-notes 已启动：http://{args.host}:{args.port}  数据库={app.config['DB_PATH']}")
    app.run(host=args.host, port=args.port, threaded=True, use_reloader=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
