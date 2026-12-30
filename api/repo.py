"""数据访问层：所有 SQL 集中在这里，路由与任务执行器只调函数、不写 SQL。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Iterable

from db.migrate import connect, now_iso


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    return connect(db_path)


# ------------------------------------------------------------------ 设置 / 配置
def settings_map(con: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in con.execute("SELECT key, value FROM app_setting")}


def update_settings(con: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, str]:
    stamp = now_iso()
    for key, value in payload.items():
        con.execute(
            "INSERT INTO app_setting (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (str(key), "" if value is None else str(value), stamp),
        )
    con.commit()
    return settings_map(con)


def list_llm_profiles(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT id, name, base_url, model, temperature, timeout_s, is_active,"
        " api_key, last_test_at, last_test_ok, last_test_ms, last_test_message"
        " FROM llm_profile ORDER BY is_active DESC, id"
    ).fetchall()
    profiles = []
    for row in rows:
        item = dict(row)
        key = item.pop("api_key") or ""
        item["api_key_masked"] = f"{key[:3]}…{key[-4:]}" if len(key) > 8 else ("已配置" if key else "")
        profiles.append(item)
    return profiles


def active_llm_profile(con: sqlite3.Connection) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT id, name, base_url, model, api_key, temperature, timeout_s"
        " FROM llm_profile WHERE is_active = 1 LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def upsert_llm_profile(
    con: sqlite3.Connection,
    *,
    name: str,
    model: str,
    api_key: str,
    base_url: str = "",
    temperature: float = 0.2,
    timeout_s: int = 60,
    is_active: bool = True,
) -> int:
    """新增或更新同名配置；同一个库里有多个入口（脚本 / 未来的设置页）都走这里。

    api_key 按用户决策明文存 SQLite（不进 git、不进日志），因此调用方不要把它写进日志。
    """

    stamp = now_iso()
    row = con.execute("SELECT id FROM llm_profile WHERE name = ?", (name,)).fetchone()
    if is_active:
        con.execute("UPDATE llm_profile SET is_active = 0")
    if row:
        con.execute(
            "UPDATE llm_profile SET model = ?, api_key = ?, base_url = ?, temperature = ?,"
            " timeout_s = ?, is_active = ?, last_test_at = NULL, last_test_ok = NULL,"
            " last_test_ms = NULL, last_test_message = NULL WHERE id = ?",
            (model, api_key, base_url, temperature, timeout_s, int(is_active), row["id"]),
        )
        profile_id = int(row["id"])
    else:
        cursor = con.execute(
            "INSERT INTO llm_profile (name, base_url, model, api_key, temperature, timeout_s,"
            " is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (name, base_url, model, api_key, temperature, timeout_s, int(is_active), stamp),
        )
        profile_id = int(cursor.lastrowid)
    con.commit()
    return profile_id


def record_llm_test(
    con: sqlite3.Connection, profile_id: int, *, ok: bool, elapsed_ms: int, message: str = ""
) -> None:
    con.execute(
        "UPDATE llm_profile SET last_test_at = ?, last_test_ok = ?, last_test_ms = ?,"
        " last_test_message = ? WHERE id = ?",
        (now_iso(), int(ok), int(elapsed_ms), message[:500], profile_id),
    )
    con.commit()


def get_llm_profile(con: sqlite3.Connection, profile_id: int) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT id, name, base_url, model, api_key, temperature, timeout_s, is_active"
        " FROM llm_profile WHERE id = ?",
        (profile_id,),
    ).fetchone()
    return dict(row) if row else None


def update_llm_profile(con: sqlite3.Connection, profile_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    """部分更新；api_key 传空字符串表示「保持原样」，避免前端回填脱敏值把 key 写坏。"""

    current = get_llm_profile(con, profile_id)
    if current is None:
        return None
    fields: dict[str, Any] = {}
    if isinstance(payload.get("name"), str) and payload["name"].strip():
        fields["name"] = payload["name"].strip()[:60]
    if isinstance(payload.get("model"), str) and payload["model"].strip():
        fields["model"] = payload["model"].strip()[:80]
    if isinstance(payload.get("base_url"), str):
        fields["base_url"] = payload["base_url"].strip()
    if isinstance(payload.get("api_key"), str) and payload["api_key"].strip():
        fields["api_key"] = payload["api_key"].strip()
    if isinstance(payload.get("temperature"), (int, float)):
        fields["temperature"] = float(payload["temperature"])
    if isinstance(payload.get("timeout_s"), (int, float)) and payload["timeout_s"] > 0:
        fields["timeout_s"] = int(payload["timeout_s"])
    if fields:
        assignments = ", ".join(f"{key} = ?" for key in fields)
        con.execute(f"UPDATE llm_profile SET {assignments} WHERE id = ?", (*fields.values(), profile_id))
        con.commit()
    return get_llm_profile(con, profile_id)


def activate_llm_profile(con: sqlite3.Connection, profile_id: int) -> dict[str, Any] | None:
    current = get_llm_profile(con, profile_id)
    if current is None:
        return None
    con.execute("UPDATE llm_profile SET is_active = 0")
    con.execute("UPDATE llm_profile SET is_active = 1 WHERE id = ?", (profile_id,))
    con.commit()
    return get_llm_profile(con, profile_id)


def delete_llm_profile(con: sqlite3.Connection, profile_id: int) -> bool:
    row = con.execute("SELECT id FROM llm_profile WHERE id = ?", (profile_id,)).fetchone()
    if row is None:
        return False
    con.execute("DELETE FROM llm_profile WHERE id = ?", (profile_id,))
    con.commit()
    return True


# ------------------------------------------------------------------ 分类 / 标签
def list_categories(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT c.id, c.name, c.color, c.sort_order,"
        " (SELECT count(*) FROM note n WHERE n.category_id = c.id AND n.deleted_at IS NULL) AS count"
        " FROM category c ORDER BY c.sort_order, c.name"
    ).fetchall()
    return [dict(row) for row in rows]


def create_category(
    con: sqlite3.Connection, name: str, color: str | None = None
) -> dict[str, Any]:
    """新增分类。名字必填、唯一、长度 1–20（与 schema 的 CHECK 一致）。"""

    clean = str(name or "").strip()
    if not 1 <= len(clean) <= 20:
        return {"ok": False, "code": "invalid_input", "message": "分类名长度需在 1–20 字之间"}
    if con.execute("SELECT 1 FROM category WHERE name = ?", (clean,)).fetchone():
        return {"ok": False, "code": "conflict", "message": f"分类「{clean}」已存在"}
    row = con.execute("SELECT coalesce(max(sort_order), 0) + 1 AS next FROM category").fetchone()
    cursor = con.execute(
        "INSERT INTO category (name, color, sort_order, created_at) VALUES (?, ?, ?, ?)",
        (clean, (color or None), int(row["next"]), now_iso()),
    )
    con.commit()
    return {"ok": True, "id": int(cursor.lastrowid), "name": clean}


def update_category(
    con: sqlite3.Connection,
    category_id: int,
    name: str | None = None,
    color: str | None = None,
    sort_order: int | None = None,
) -> dict[str, Any]:
    """改名 / 换色 / 调顺序。改名撞名直接拒（分类不像标签可以合并）。"""

    row = con.execute("SELECT id, name FROM category WHERE id = ?", (category_id,)).fetchone()
    if row is None:
        return {"ok": False, "code": "not_found", "message": "分类不存在"}

    fields: dict[str, Any] = {}
    if name is not None:
        clean = str(name).strip()
        if not 1 <= len(clean) <= 20:
            return {"ok": False, "code": "invalid_input", "message": "分类名长度需在 1–20 字之间"}
        if clean != row["name"]:
            if con.execute("SELECT 1 FROM category WHERE name = ?", (clean,)).fetchone():
                return {"ok": False, "code": "conflict", "message": f"分类「{clean}」已存在"}
            fields["name"] = clean
    if color is not None:
        fields["color"] = str(color).strip() or None
    if sort_order is not None:
        fields["sort_order"] = int(sort_order)

    if fields:
        assignments = ", ".join(f"{key} = ?" for key in fields)
        con.execute(
            f"UPDATE category SET {assignments} WHERE id = ?", (*fields.values(), category_id)
        )
        con.commit()
    return {"ok": True, "id": category_id, **fields}


def delete_category(con: sqlite3.Connection, category_id: int) -> dict[str, Any]:
    """删除空分类。有笔记就拒，并把篇数告诉调用方；只剩一个分类时也拒。"""

    row = con.execute("SELECT id, name FROM category WHERE id = ?", (category_id,)).fetchone()
    if row is None:
        return {"ok": False, "code": "not_found", "message": "分类不存在"}
    used = con.execute(
        "SELECT count(*) AS n FROM note WHERE category_id = ? AND deleted_at IS NULL",
        (category_id,),
    ).fetchone()["n"]
    if used:
        return {
            "ok": False,
            "code": "conflict",
            "message": f"「{row['name']}」下还有 {used} 篇笔记，先把它们改成别的分类",
        }
    total = con.execute("SELECT count(*) AS n FROM category").fetchone()["n"]
    if total <= 1:
        return {"ok": False, "code": "conflict", "message": "至少要保留一个分类"}
    con.execute("DELETE FROM category WHERE id = ?", (category_id,))
    con.commit()
    return {"ok": True, "deleted": category_id}


def list_tags(con: sqlite3.Connection, query: str = "") -> list[dict[str, Any]]:
    sql = (
        "SELECT t.id, t.name, count(nt.note_id) AS count FROM tag t"
        " LEFT JOIN note_tag nt ON nt.tag_id = t.id"
        " LEFT JOIN note n ON n.id = nt.note_id AND n.deleted_at IS NULL"
    )
    params: list[Any] = []
    if query:
        sql += " WHERE t.name LIKE ?"
        params.append(f"%{query}%")
    sql += " GROUP BY t.id ORDER BY count DESC, t.name"
    return [dict(row) for row in con.execute(sql, params)]


def _ensure_tags(con: sqlite3.Connection, names: Iterable[str]) -> list[int]:
    stamp = now_iso()
    ids: list[int] = []
    for name in names:
        clean = str(name).strip().lstrip("#")
        if not clean:
            continue
        con.execute("INSERT OR IGNORE INTO tag (name, created_at) VALUES (?, ?)", (clean, stamp))
        row = con.execute("SELECT id FROM tag WHERE name = ?", (clean,)).fetchone()
        if row:
            ids.append(int(row["id"]))
    return ids


def set_note_tags(con: sqlite3.Connection, note_id: str, names: Iterable[str]) -> None:
    tag_ids = _ensure_tags(con, names)
    con.execute("DELETE FROM note_tag WHERE note_id = ?", (note_id,))
    con.executemany(
        "INSERT OR IGNORE INTO note_tag (note_id, tag_id, source) VALUES (?, ?, 'auto')",
        [(note_id, tag_id) for tag_id in tag_ids],
    )


def note_tags(con: sqlite3.Connection, note_id: str) -> list[str]:
    rows = con.execute(
        "SELECT t.name FROM tag t JOIN note_tag nt ON nt.tag_id = t.id"
        " WHERE nt.note_id = ? ORDER BY t.name",
        (note_id,),
    ).fetchall()
    return [row["name"] for row in rows]


def rename_tag(con: sqlite3.Connection, tag_id: int, new_name: str) -> dict[str, Any]:
    """改名；目标名已存在就合并（把关联挪过去再删旧标签），避免造出重复标签。"""

    new_name = str(new_name or "").strip().lstrip("#")
    if not new_name:
        return {"ok": False, "code": "invalid_input", "message": "标签名不能为空"}
    row = con.execute("SELECT id, name FROM tag WHERE id = ?", (tag_id,)).fetchone()
    if row is None:
        return {"ok": False, "code": "not_found", "message": "标签不存在"}
    if row["name"] == new_name:
        return {"ok": True, "merged": False, "tag_id": tag_id, "name": new_name}

    existing = con.execute("SELECT id FROM tag WHERE name = ?", (new_name,)).fetchone()
    if existing:
        con.execute(
            "INSERT OR IGNORE INTO note_tag (note_id, tag_id, source)"
            " SELECT note_id, ?, source FROM note_tag WHERE tag_id = ?",
            (int(existing["id"]), tag_id),
        )
        con.execute("DELETE FROM note_tag WHERE tag_id = ?", (tag_id,))
        con.execute("DELETE FROM tag WHERE id = ?", (tag_id,))
        con.commit()
        return {"ok": True, "merged": True, "tag_id": int(existing["id"]), "name": new_name}

    try:
        con.execute("UPDATE tag SET name = ? WHERE id = ?", (new_name, tag_id))
        con.commit()
    except sqlite3.IntegrityError:
        con.rollback()
        return {"ok": False, "code": "conflict", "message": "标签名冲突，请重试"}
    return {"ok": True, "merged": False, "tag_id": tag_id, "name": new_name}


def delete_tag(con: sqlite3.Connection, tag_id: int) -> bool:
    row = con.execute("SELECT id FROM tag WHERE id = ?", (tag_id,)).fetchone()
    if row is None:
        return False
    con.execute("DELETE FROM note_tag WHERE tag_id = ?", (tag_id,))
    con.execute("DELETE FROM tag WHERE id = ?", (tag_id,))
    con.commit()
    return True


# ------------------------------------------------------------------ 术语替换表
def list_terms(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT id, wrong, right, is_regex, enabled, hit_count, created_at, updated_at"
        " FROM term_map ORDER BY hit_count DESC, id"
    ).fetchall()
    return [dict(row) for row in rows]


def create_term(
    con: sqlite3.Connection,
    *,
    wrong: str,
    right: str,
    is_regex: bool = True,
    enabled: bool = True,
) -> dict[str, Any]:
    wrong = str(wrong or "").strip()
    right = str(right or "").strip()
    if not wrong or not right:
        return {"ok": False, "code": "invalid_input", "message": "wrong 和 right 都不能为空"}
    if wrong == right:
        return {"ok": False, "code": "invalid_input", "message": "wrong 与 right 相同，没有意义"}
    stamp = now_iso()
    try:
        cursor = con.execute(
            "INSERT INTO term_map (wrong, right, is_regex, enabled, hit_count, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 0, ?, ?)",
            (wrong, right, int(is_regex), int(enabled), stamp, stamp),
        )
        con.commit()
    except sqlite3.IntegrityError:
        con.rollback()
        return {"ok": False, "code": "conflict", "message": f"「{wrong}」这条规则已存在"}
    return {"ok": True, "id": int(cursor.lastrowid)}


def update_term(con: sqlite3.Connection, term_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    row = con.execute("SELECT id FROM term_map WHERE id = ?", (term_id,)).fetchone()
    if row is None:
        return None
    fields: dict[str, Any] = {}
    for key in ("wrong", "right"):
        if isinstance(payload.get(key), str) and payload[key].strip():
            fields[key] = payload[key].strip()
    for key in ("is_regex", "enabled"):
        if key in payload:
            fields[key] = 1 if payload[key] in (True, 1, "1", "true", "True") else 0
    if fields:
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        try:
            con.execute(f"UPDATE term_map SET {assignments} WHERE id = ?",
                        (*fields.values(), term_id))
            con.commit()
        except sqlite3.IntegrityError:
            con.rollback()
            return None
    item = con.execute(
        "SELECT id, wrong, right, is_regex, enabled, hit_count FROM term_map WHERE id = ?", (term_id,)
    ).fetchone()
    return dict(item) if item else None


def delete_term(con: sqlite3.Connection, term_id: int) -> bool:
    row = con.execute("SELECT id FROM term_map WHERE id = ?", (term_id,)).fetchone()
    if row is None:
        return False
    con.execute("DELETE FROM term_map WHERE id = ?", (term_id,))
    con.commit()
    return True


def bump_term_hits(con: sqlite3.Connection, hits: dict[str, int]) -> None:
    for wrong, count in hits.items():
        con.execute(
            "UPDATE term_map SET hit_count = hit_count + ? WHERE wrong = ?", (int(count), wrong)
        )
    con.commit()


# ------------------------------------------------------------------ 任务
def create_task(
    con: sqlite3.Connection,
    *,
    share_text: str,
    category_id: int | None,
    kind: str = "create",
    aweme_id: str | None = None,
    note_id: str | None = None,
    llm_profile_id: int | None = None,
    retry_of: str | None = None,
    source: str = "web",
) -> dict[str, Any]:
    task_id = new_id("t")
    con.execute(
        "INSERT INTO task (id, kind, share_text, aweme_id, note_id, category_id, status, stage,"
        " queued_at, llm_profile_id, retry_of, source)"
        " VALUES (?, ?, ?, ?, ?, ?, 'queued', 'queued', ?, ?, ?, ?)",
        (task_id, kind, share_text, aweme_id, note_id, category_id, now_iso(),
         llm_profile_id, retry_of, source),
    )
    con.commit()
    return get_task(con, task_id)


def list_tasks(
    con: sqlite3.Connection,
    *,
    status: str | None = None,
    source: str | None = None,
    kind: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """历史任务列表（网页 / 命令行都算），按提交时间倒序。

    关联出笔记标题与分类名，前端不必再逐条请求详情；``degrade_flags`` 反序列化成 dict。
    """

    where: list[str] = []
    params: list[Any] = []
    if status:
        where.append("t.status = ?")
        params.append(status)
    if source:
        where.append("t.source = ?")
        params.append(source)
    if kind:
        where.append("t.kind = ?")
        params.append(kind)
    clause = f" WHERE {' AND '.join(where)}" if where else ""

    total = con.execute(f"SELECT COUNT(*) AS n FROM task t{clause}", params).fetchone()["n"]
    rows = con.execute(
        "SELECT t.*, n.title AS note_title, c.name AS category_name,"
        " n.deleted_at AS note_deleted_at"
        " FROM task t"
        " LEFT JOIN note n ON n.id = t.note_id"
        " LEFT JOIN category c ON c.id = t.category_id"
        f"{clause} ORDER BY t.queued_at DESC, t.id DESC LIMIT ? OFFSET ?",
        (*params, int(limit), int(offset)),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["degrade_flags"] = json.loads(item.get("degrade_flags") or "{}")
        items.append(item)
    return {"items": items, "total": int(total), "limit": int(limit), "offset": int(offset)}


def get_task(con: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = con.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return None
    task = dict(row)
    task["degrade_flags"] = json.loads(task.get("degrade_flags") or "{}")
    return task


def running_or_queued_by_aweme(con: sqlite3.Connection, aweme_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM task WHERE aweme_id = ? AND status IN ('queued','running') LIMIT 1",
        (aweme_id,),
    ).fetchone()
    return dict(row) if row else None


def claim_next_task(con: sqlite3.Connection) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT id FROM task WHERE status = 'queued' ORDER BY queued_at LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    task_id = row["id"]
    cur = con.execute(
        "UPDATE task SET status = 'running', started_at = ?, stage = 'parse_link', progress = 5"
        " WHERE id = ? AND status = 'queued'",
        (now_iso(), task_id),
    )
    con.commit()
    if cur.rowcount != 1:  # 被别的线程抢走了
        return None
    return get_task(con, task_id)


def update_task(con: sqlite3.Connection, task_id: str, **fields: Any) -> None:
    if not fields:
        return
    if "degrade_flags" in fields and not isinstance(fields["degrade_flags"], str):
        fields["degrade_flags"] = json.dumps(fields["degrade_flags"], ensure_ascii=False)
    assignments = ", ".join(f"{key} = ?" for key in fields)
    con.execute(f"UPDATE task SET {assignments} WHERE id = ?", (*fields.values(), task_id))
    con.commit()


def finish_task(
    con: sqlite3.Connection,
    task_id: str,
    status: str,
    *,
    note_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    task = get_task(con, task_id)
    started = (task or {}).get("started_at")
    duration_ms = None
    if started:
        from datetime import datetime, timezone, timedelta

        tz = timezone(timedelta(hours=8))
        try:
            start_dt = datetime.fromisoformat(started)
            duration_ms = int((datetime.now(tz) - start_dt).total_seconds() * 1000)
        except ValueError:
            duration_ms = None
    con.execute(
        "UPDATE task SET status = ?, finished_at = ?, duration_ms = ?, stage = ?, progress = ?,"
        " note_id = COALESCE(?, note_id), error_code = ?, error_message = ? WHERE id = ?",
        (
            status,
            now_iso(),
            duration_ms,
            "done" if status == "succeeded" else (task or {}).get("stage", "queued"),
            100 if status == "succeeded" else (task or {}).get("progress", 0),
            note_id,
            error_code,
            error_message,
            task_id,
        ),
    )
    con.commit()


def mark_interrupted(con: sqlite3.Connection) -> int:
    """服务启动时把「跑了一半」的任务改判为 interrupted（ADR-0002 要求）。"""

    cur = con.execute(
        "UPDATE task SET status = 'interrupted', finished_at = ?,"
        " error_code = 'interrupted', error_message = '服务重启，任务已中断'"
        " WHERE status = 'running'",
        (now_iso(),),
    )
    con.commit()
    return cur.rowcount


def add_event(
    con: sqlite3.Connection,
    task_id: str,
    event_type: str,
    *,
    stage: str | None = None,
    message: str = "",
    payload: dict[str, Any] | None = None,
) -> int:
    cur = con.execute(
        "INSERT INTO task_event (task_id, type, stage, message, payload, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (task_id, event_type, stage, message, json.dumps(payload or {}, ensure_ascii=False), now_iso()),
    )
    con.commit()
    return int(cur.lastrowid)


def list_events(con: sqlite3.Connection, task_id: str, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT * FROM task_event WHERE task_id = ? AND id > ? ORDER BY id LIMIT ?",
        (task_id, after_id, limit),
    ).fetchall()
    events = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.get("payload") or "{}")
        events.append(item)
    return events


# ------------------------------------------------------------------ 作品 / 笔记
def upsert_aweme(con: sqlite3.Connection, metadata: dict[str, Any], audio_url: str = "") -> str:
    aweme_id = str(metadata.get("aweme_id") or "")
    stamp = now_iso()
    con.execute(
        "INSERT INTO aweme (aweme_id, title, author, description, source_url, published_at,"
        " audio_url, digg_count, comment_count, collect_count, share_count, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(aweme_id) DO UPDATE SET title=excluded.title, author=excluded.author,"
        " description=excluded.description, source_url=excluded.source_url,"
        " published_at=excluded.published_at, audio_url=excluded.audio_url,"
        " digg_count=excluded.digg_count, comment_count=excluded.comment_count,"
        " collect_count=excluded.collect_count, share_count=excluded.share_count,"
        " updated_at=excluded.updated_at",
        (
            aweme_id,
            metadata.get("title") or "",
            metadata.get("author") or "",
            metadata.get("desc") or "",
            metadata.get("source_url") or "",
            metadata.get("published_at"),
            audio_url,
            metadata.get("digg_count"),
            metadata.get("comment_count"),
            metadata.get("collect_count"),
            metadata.get("share_count"),
            stamp,
            stamp,
        ),
    )
    con.commit()
    return aweme_id


def find_live_note_by_aweme(con: sqlite3.Connection, aweme_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT id, title FROM note WHERE aweme_id = ? AND deleted_at IS NULL", (aweme_id,)
    ).fetchone()
    return dict(row) if row else None


def insert_note(
    con: sqlite3.Connection,
    *,
    aweme_id: str,
    category_id: int,
    title: str,
    note_version: str,
    summary_points: list[str],
    page_text: str,
    transcript: str,
    transcript_raw: str,
    asr_engine: str,
    asr_model: str,
    asr_ms: int,
    degraded_reason: str | None,
    task_id: str,
    tags: Iterable[str],
    audio_path: str = "",
) -> str:
    note_id = new_id("n")
    stamp = now_iso()
    summary = list(summary_points or [])
    con.execute(
        "INSERT INTO note (id, aweme_id, category_id, title, note_version, summary_first,"
        " summary_count, has_page_text, has_transcript, has_summary, degraded_reason,"
        " created_by_task, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            note_id,
            aweme_id,
            category_id,
            title,
            note_version,
            summary[0] if summary else "",
            len(summary),
            1 if page_text else 0,
            1 if transcript else 0,
            1 if summary else 0,
            degraded_reason,
            task_id,
            stamp,
            stamp,
        ),
    )
    con.execute(
        "INSERT INTO note_material (note_id, page_text, transcript_raw, transcript,"
        " summary_points, asr_engine, asr_model, asr_ms, audio_path, fetched_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            note_id,
            page_text,
            transcript_raw,
            transcript,
            json.dumps(summary, ensure_ascii=False),
            asr_engine,
            asr_model,
            asr_ms,
            audio_path,
            stamp,
        ),
    )
    set_note_tags(con, note_id, tags)
    con.commit()
    return note_id


def record_probes(con: sqlite3.Connection, task_id: str, probes: Iterable[dict[str, Any]]) -> None:
    stamp = now_iso()
    rows = [
        (
            task_id,
            str(probe.get("strategy") or "unknown"),
            1 if probe.get("ok") else 0,
            probe.get("http_status"),
            probe.get("audio_bytes"),
            str(probe.get("note") or ""),
            stamp,
        )
        for probe in probes
    ]
    if rows:
        con.executemany(
            "INSERT INTO fetch_probe (task_id, strategy, ok, http_status, audio_bytes, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        con.commit()


_NOT_CARD_COLUMNS = {"page_text", "transcript", "transcript_raw", "summary_points"}


def all_live_notes(con: sqlite3.Connection) -> list[dict[str, Any]]:
    """全库导出用：未删除的笔记，带 material 与标签（量级是「个人知识库」，直接全量取）。"""

    ids = [
        row["id"]
        for row in con.execute(
            "SELECT id FROM note WHERE deleted_at IS NULL ORDER BY category_id, created_at DESC"
        )
    ]
    notes = []
    for note_id in ids:
        note = get_note(con, note_id)
        if note is not None:
            notes.append(note)
    return notes


def list_notes(
    con: sqlite3.Connection,
    *,
    query: str = "",
    category_id: int | None = None,
    tag: str = "",
    limit: int = 20,
    page: int = 1,
) -> dict[str, Any]:
    where = ["n.deleted_at IS NULL"]
    params: list[Any] = []
    if query:
        where.append(
            "(n.title LIKE ? OR n.summary_first LIKE ? OR EXISTS ("
            " SELECT 1 FROM note_material m WHERE m.note_id = n.id AND m.transcript LIKE ?))"
        )
        like = f"%{query}%"
        params.extend([like, like, like])
    if category_id:
        where.append("n.category_id = ?")
        params.append(category_id)
    if tag:
        where.append(
            "EXISTS (SELECT 1 FROM note_tag nt JOIN tag t ON t.id = nt.tag_id"
            " WHERE nt.note_id = n.id AND t.name = ?)"
        )
        params.append(tag)

    clause = " WHERE " + " AND ".join(where)
    total = con.execute(f"SELECT count(*) FROM note n{clause}", params).fetchone()[0]
    offset = max(page - 1, 0) * limit
    rows = con.execute(
        "SELECT n.id, n.aweme_id, n.title, n.note_version, n.summary_first, n.summary_count,"
        " n.has_transcript, n.created_at, c.id AS category_id, c.name AS category_name,"
        " a.author AS author"
        f" FROM note n JOIN category c ON c.id = n.category_id"
        " LEFT JOIN aweme a ON a.aweme_id = n.aweme_id"
        f"{clause} ORDER BY n.created_at DESC, n.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["tags"] = note_tags(con, item["id"])
        items.append(item)
    return {"items": items, "total": total, "page": page, "limit": limit}


def get_note(con: sqlite3.Connection, note_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT n.*, c.name AS category_name, a.author, a.source_url, a.published_at,"
        " a.digg_count, a.comment_count, a.collect_count, a.share_count"
        " FROM note n JOIN category c ON c.id = n.category_id"
        " LEFT JOIN aweme a ON a.aweme_id = n.aweme_id WHERE n.id = ?",
        (note_id,),
    ).fetchone()
    if row is None:
        return None
    note = dict(row)
    material = con.execute("SELECT * FROM note_material WHERE note_id = ?", (note_id,)).fetchone()
    if material:
        note["material"] = dict(material)
        note["material"]["summary_points"] = json.loads(
            note["material"].get("summary_points") or "[]"
        )
    else:
        note["material"] = {"page_text": "", "transcript": "", "transcript_raw": "",
                            "summary_points": []}
    note["tags"] = note_tags(con, note_id)
    task = con.execute(
        "SELECT id, status, duration_ms, queued_at FROM task WHERE note_id = ?"
        " ORDER BY queued_at DESC LIMIT 1",
        (note_id,),
    ).fetchone()
    note["task"] = dict(task) if task else None
    return note


def update_note(con: sqlite3.Connection, note_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    note = get_note(con, note_id)
    if note is None:
        return None
    fields: dict[str, Any] = {}
    if isinstance(payload.get("title"), str) and payload["title"].strip():
        fields["title"] = payload["title"].strip()[:200]
    if isinstance(payload.get("my_thoughts"), str):
        fields["my_thoughts"] = payload["my_thoughts"]
    if isinstance(payload.get("category_id"), int):
        fields["category_id"] = payload["category_id"]
    if fields:
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        con.execute(f"UPDATE note SET {assignments} WHERE id = ?", (*fields.values(), note_id))
    if isinstance(payload.get("tags"), list):
        set_note_tags(con, note_id, payload["tags"])
    con.commit()

    updated = get_note(con, note_id)
    if updated is None:
        return None
    changed = _diff_fields(note, updated)
    if changed:
        add_revision(con, updated, changed_fields=changed, author="user")
    return updated


def _diff_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """只关心人看得懂、值得存档的字段，避免 updated_at 抖动造出一堆空修订。"""

    tracked = ("title", "my_thoughts", "category_id", "tags",
               "note_version", "summary_count")
    changed = [name for name in tracked if before.get(name) != after.get(name)]
    if (before.get("material") or {}).get("summary_points") != (after.get("material") or {}).get("summary_points"):
        changed.append("summary_points")
    return changed


def add_revision(
    con: sqlite3.Connection,
    note: dict[str, Any],
    *,
    changed_fields: list[str],
    author: str = "user",
) -> int:
    """按当前内容存一版修订，返回 rev_no。 """

    from .render import note_to_markdown

    next_rev = con.execute(
        "SELECT coalesce(max(rev_no), 0) + 1 FROM note_revision WHERE note_id = ?", (note["id"],)
    ).fetchone()[0]
    con.execute(
        "INSERT INTO note_revision (note_id, rev_no, content_md, changed_fields, author, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (note["id"], next_rev, note_to_markdown(note),
         json.dumps(changed_fields, ensure_ascii=False), author, now_iso()),
    )
    con.commit()
    return int(next_rev)


def list_revisions(con: sqlite3.Connection, note_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT rev_no, changed_fields, author, created_at, length(content_md) AS md_chars"
        " FROM note_revision WHERE note_id = ? ORDER BY rev_no DESC LIMIT ?",
        (note_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def get_revision(con: sqlite3.Connection, note_id: str, rev_no: int) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT rev_no, content_md, changed_fields, author, created_at"
        " FROM note_revision WHERE note_id = ? AND rev_no = ?",
        (note_id, rev_no),
    ).fetchone()
    return dict(row) if row else None


def restore_revision(con: sqlite3.Connection, note_id: str, rev_no: int) -> dict[str, Any] | None:
    """把某个修订里能安全回滚的字段写回笔记，并再存一版修订（不丢历史）。"""

    from .render import parse_note_markdown

    revision = get_revision(con, note_id, rev_no)
    note = get_note(con, note_id)
    if revision is None or note is None:
        return None
    parsed = parse_note_markdown(revision["content_md"] or "")
    if not parsed:
        return None

    stamp = now_iso()
    fields: dict[str, Any] = {}
    if parsed.get("title"):
        fields["title"] = str(parsed["title"])[:200]
    if "my_thoughts" in parsed:
        fields["my_thoughts"] = parsed["my_thoughts"]
    if parsed.get("summary_points"):
        fields["summary_count"] = len(parsed["summary_points"])
        fields["summary_first"] = parsed["summary_points"][0][:200]
        fields["has_summary"] = 1
    if fields:
        fields["updated_at"] = stamp
        assignments = ", ".join(f"{key} = ?" for key in fields)
        con.execute(f"UPDATE note SET {assignments} WHERE id = ?", (*fields.values(), note_id))
    if parsed.get("summary_points"):
        con.execute(
            "UPDATE note_material SET summary_points = ? WHERE note_id = ?",
            (json.dumps(parsed["summary_points"], ensure_ascii=False), note_id),
        )
    if isinstance(parsed.get("tags"), list):
        set_note_tags(con, note_id, parsed["tags"])
    con.commit()

    restored = get_note(con, note_id)
    if restored:
        add_revision(con, restored, changed_fields=[f"restore:{rev_no}"], author="restore")
    return restored
