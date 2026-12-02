"""Append-only audit trail: who did what, to which server, and what happened. Stored in SQLite."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "audit.db"
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS audit (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   at TEXT NOT NULL, operator TEXT NOT NULL, source TEXT NOT NULL,
                   action TEXT NOT NULL, target TEXT, result TEXT, detail TEXT)""")
    return c


def record(operator: str, source: str, action: str, target: str = "", result: str = "", detail: str = "") -> None:
    row = (datetime.now(timezone.utc).isoformat(timespec="seconds"), (operator or "unknown")[:60], source[:60],
           action[:80], target[:80], result[:60], detail[:500])
    with _lock, _conn() as c:
        c.execute("INSERT INTO audit (at, operator, source, action, target, result, detail) VALUES (?,?,?,?,?,?,?)", row)


def recent(limit: int = 50) -> list[dict]:
    with _lock, _conn() as c:
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
