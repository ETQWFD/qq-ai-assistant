"""持久化记忆：SQLite 保存会话、消息、摘要和长期记忆点。

重启后记忆不丢；每个联系人/群成员一段独立记忆。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT UNIQUE NOT NULL,
    target_type TEXT NOT NULL DEFAULT 'private',
    target_id   TEXT NOT NULL DEFAULT '',
    user_id     TEXT NOT NULL DEFAULT '',
    nickname    TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    summarized_upto INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS facts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    content    TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


class MemoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (DATA_DIR / "memory.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=8)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------------ #
    # 会话
    # ------------------------------------------------------------------ #
    def upsert_session(self, key: str, *, target_type: str, target_id: str,
                       user_id: str, nickname: str) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute("SELECT id FROM sessions WHERE key=?", (key,))
            row = cur.fetchone()
            if row:
                self._conn.execute(
                    "UPDATE sessions SET updated_at=?, nickname=?, target_id=?, user_id=? WHERE id=?",
                    (now, nickname, target_id, user_id, row["id"]))
                self._conn.commit()
                return int(row["id"])
            cur = self._conn.execute(
                "INSERT INTO sessions(key,target_type,target_id,user_id,nickname,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (key, target_type, target_id, user_id, nickname, now, now))
            self._conn.commit()
            return int(cur.lastrowid)

    def list_sessions(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) AS msg_count,"
                " (SELECT COUNT(*) FROM facts f WHERE f.session_id=s.id) AS fact_count"
                " FROM sessions s ORDER BY s.updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_session(self, session_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def clear_session(self, session_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM facts WHERE session_id=?", (session_id,))
            self._conn.execute(
                "UPDATE sessions SET summary='', summarized_upto=0, updated_at=? WHERE id=?",
                (time.time(), session_id))
            self._conn.commit()

    def delete_session(self, session_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM facts WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self._conn.commit()

    # ------------------------------------------------------------------ #
    # 消息
    # ------------------------------------------------------------------ #
    def add_message(self, session_id: int, role: str, content: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages(session_id, role, content, created_at) VALUES(?,?,?,?)",
                (session_id, role, content[:2000], time.time()))
            self._conn.execute("UPDATE sessions SET updated_at=? WHERE id=?",
                               (time.time(), session_id))
            self._conn.commit()

    def history(self, session_id: int, limit: int = 16) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, max(1, limit))).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def count(self, session_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE session_id=?", (session_id,)).fetchone()
        return int(row["c"])

    def messages(self, session_id: int, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content, created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ------------------------------------------------------------------ #
    # 摘要与长期记忆
    # ------------------------------------------------------------------ #
    def summary(self, session_id: int) -> str:
        with self._lock:
            row = self._conn.execute("SELECT summary FROM sessions WHERE id=?", (session_id,)).fetchone()
        return (row["summary"] if row else "") or ""

    def set_summary(self, session_id: int, summary: str, upto: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE sessions SET summary=?, summarized_upto=? WHERE id=?",
                               (summary, upto, session_id))
            self._conn.commit()

    def summarized_upto(self, session_id: int) -> int:
        with self._lock:
            row = self._conn.execute("SELECT summarized_upto FROM sessions WHERE id=?",
                                     (session_id,)).fetchone()
        return int(row["summarized_upto"]) if row else 0

    def add_fact(self, session_id: int, content: str) -> int:
        content = content.strip()[:300]
        if not content:
            return 0
        with self._lock:
            dup = self._conn.execute(
                "SELECT id FROM facts WHERE session_id=? AND content=?", (session_id, content)).fetchone()
            if dup:
                return int(dup["id"])
            cur = self._conn.execute(
                "INSERT INTO facts(session_id, content, created_at) VALUES(?,?,?)",
                (session_id, content, time.time()))
            self._conn.commit()
            return int(cur.lastrowid)

    def facts(self, session_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, content, created_at FROM facts WHERE session_id=? ORDER BY id",
                (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def delete_fact(self, fact_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM facts WHERE id=?", (fact_id,))
            self._conn.commit()

    # ------------------------------------------------------------------ #
    def stats(self) -> dict[str, Any]:
        with self._lock:
            sessions = self._conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
            messages = self._conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
            facts = self._conn.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"]
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"sessions": sessions, "messages": messages, "facts": facts,
                "size_kb": round(size / 1024, 1), "path": str(self.path)}


memory = MemoryStore()
