"""SQLite 会话与消息存储（标准库实现，无需额外依赖）。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.config import settings

_DB_PATH: Path = settings.DATA_DIR / "outs.db"


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id         TEXT PRIMARY KEY,
                title      TEXT NOT NULL DEFAULT '新会话',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                role       TEXT NOT NULL,
                content    TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
            -- 滚动背景摘要：掉出近期窗口的旧消息浓缩成一份备忘，
            -- covered_count = 已并入摘要的旧消息条数（按全量历史正序计）
            CREATE TABLE IF NOT EXISTS session_memory (
                session_id    TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                summary       TEXT NOT NULL DEFAULT '',
                covered_count INTEGER NOT NULL DEFAULT 0
            );
            -- 运行时设置：设置面板覆盖 config.env 默认值，热生效（无需重启）
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # 旧库迁移：置顶时间戳（NULL=未置顶；有值时按它倒序排到列表最前）
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "pinned_at" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN pinned_at TEXT")
        # 旧库迁移：消息附带的图片路径 JSON 数组（如 ["/images/xxx.jpg"]）
        msg_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "images" not in msg_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")
        # 旧库迁移：消息种类——normal=普通对话，analyze=「剖析对话」生成的会诊报告
        if "kind" not in msg_cols:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN kind TEXT NOT NULL DEFAULT 'normal'"
            )


def create_session() -> str:
    sid = uuid.uuid4().hex
    now = datetime.now().isoformat(timespec="seconds")
    with _conn() as conn:
        conn.execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (sid, "新会话", now, now),
        )
    return sid


def get_all_settings() -> dict[str, str]:
    """返回全部自定义设置（覆盖 config.env 默认值的项）。"""
    with _conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def save_settings(items: dict[str, str]) -> None:
    """批量 upsert 自定义设置。"""
    with _conn() as conn:
        for k, v in items.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, v),
            )


def touch_session(session_id: str, title: str | None = None) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _conn() as conn:
        if title:
            conn.execute(
                "UPDATE sessions SET updated_at = ?, title = ? WHERE id = ?",
                (now, title[:30], session_id),
            )
        else:
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )


def add_message(
    session_id: str,
    role: str,
    content: str,
    images: list[str] | None = None,
    kind: str = "normal",
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    images_json = json.dumps(images or [], ensure_ascii=False)
    with _conn() as conn:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, images, kind, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, role, content, images_json, kind, now),
        )
        conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
        )


def _row_to_msg(r: sqlite3.Row) -> dict[str, Any]:
    try:
        images = json.loads(r["images"]) if r.keys().count("images") and r["images"] else []
    except (json.JSONDecodeError, TypeError):
        images = []
    return {
        "role": r["role"],
        "content": r["content"],
        "images": images,
        "kind": r["kind"] if r.keys().count("kind") else "normal",
    }


def get_history(session_id: str, limit: int) -> list[dict[str, Any]]:
    """取最近 limit 条消息，按时间正序返回。"""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT role, content, images, kind FROM ( "
            "SELECT id, role, content, images, kind FROM messages WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?"
            ") ORDER BY id ASC",
            (session_id, limit),
        ).fetchall()
    return [_row_to_msg(r) for r in rows]


def get_all_history(session_id: str) -> list[dict[str, Any]]:
    """取会话全部消息，按时间正序（滚动摘要用）。"""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT role, content, images, kind FROM messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    return [_row_to_msg(r) for r in rows]


def get_memory(session_id: str) -> tuple[str, int]:
    """读滚动背景摘要：(摘要文本, 已覆盖旧消息条数)；无记录返回 ('', 0)。"""
    with _conn() as conn:
        row = conn.execute(
            "SELECT summary, covered_count FROM session_memory WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return (row["summary"], row["covered_count"]) if row else ("", 0)


def upsert_memory(session_id: str, summary: str, covered_count: int) -> None:
    with _conn() as conn:
        conn.execute(
            "INSERT INTO session_memory (session_id, summary, covered_count) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET "
            "summary = excluded.summary, covered_count = excluded.covered_count",
            (session_id, summary, covered_count),
        )


def list_sessions() -> list[dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, title, created_at, updated_at, pinned_at FROM sessions "
            "ORDER BY (pinned_at IS NOT NULL) DESC, pinned_at DESC, updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def session_exists(session_id: str) -> bool:
    with _conn() as conn:
        return conn.execute(
            "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
        ).fetchone() is not None


def rename_session(session_id: str, title: str) -> None:
    with _conn() as conn:
        conn.execute(
            "UPDATE sessions SET title = ? WHERE id = ?",
            (title[:30] or "新会话", session_id),
        )


def set_pinned(session_id: str, pinned: bool) -> None:
    pinned_at = datetime.now().isoformat(timespec="seconds") if pinned else None
    with _conn() as conn:
        conn.execute(
            "UPDATE sessions SET pinned_at = ? WHERE id = ?",
            (pinned_at, session_id),
        )


def get_messages(session_id: str) -> list[dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, role, content, images, kind, created_at FROM messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    msgs: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["images"] = json.loads(r["images"] or "[]")
        except json.JSONDecodeError:
            item["images"] = []
        msgs.append(item)
    return msgs


def delete_session(session_id: str) -> None:
    with _conn() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
