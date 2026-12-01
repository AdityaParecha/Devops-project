"""SQLite-backed Incident Memory & MTTR Analytics (Hivemind)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any


class IncidentMemory:
    """Persists incidents, actions, verifications, and MTTR metrics across restarts."""

    def __init__(self, db_path: Path | str | None = None):
        default_path = Path(__file__).resolve().parent.parent.parent / "data" / "incident_memory.db"
        self.db_path = Path(db_path) if db_path else default_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    host TEXT,
                    severity TEXT,
                    source TEXT NOT NULL DEFAULT 'manual',
                    tier TEXT,
                    action_id TEXT,
                    plan_id TEXT,
                    status TEXT NOT NULL DEFAULT 'DETECTED',
                    suppressed_count INTEGER NOT NULL DEFAULT 0,
                    detected_at TEXT NOT NULL,
                    resolved_at TEXT,
                    mttr_seconds REAL,
                    summary TEXT,
                    details_json TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_incidents_key ON incidents(incident_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_incidents_plan ON incidents(plan_id)")

    def record_detection(
        self,
        *,
        incident_key: str,
        title: str,
        host: str | None,
        severity: str,
        source: str,
        tier: str,
        action_id: str | None,
        plan_id: str | None,
        suppressed_count: int,
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            # Avoid duplicate open rows for the same plan_id
            if plan_id:
                existing = conn.execute("SELECT id FROM incidents WHERE plan_id = ?", (plan_id,)).fetchone()
                if existing:
                    return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO incidents (
                    incident_key, title, host, severity, source, tier, action_id, plan_id,
                    status, suppressed_count, detected_at, summary, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DETECTED', ?, ?, ?, ?)
                """,
                (
                    incident_key, title, host, severity, source, tier, action_id, plan_id,
                    suppressed_count, now, summary[:1000], json.dumps(details or {}, default=str)[:4000],
                ),
            )
            return int(cur.lastrowid)

    def record_resolution(self, plan_id: str, status: str, action_id: str | None = None) -> dict | None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE plan_id = ? ORDER BY id DESC LIMIT 1", (plan_id,)).fetchone()
            if not row:
                return None
            mttr = None
            try:
                det_dt = datetime.fromisoformat(row["detected_at"])
                mttr = round(max(0.0, (now_dt - det_dt).total_seconds()), 2)
            except Exception:
                pass
            conn.execute(
                """
                UPDATE incidents
                SET status = ?, resolved_at = ?, mttr_seconds = ?, action_id = COALESCE(?, action_id)
                WHERE id = ?
                """,
                (status, now, mttr, action_id, row["id"]),
            )
            return {"id": row["id"], "status": status, "mttr_seconds": mttr}

    def recall(self, incident_key: str, title: str | None = None) -> dict | None:
        """Look up past occurrences and proven fixes for a similar incident."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT status, action_id, mttr_seconds, resolved_at, detected_at
                FROM incidents
                WHERE incident_key = ? OR (? IS NOT NULL AND title = ?)
                ORDER BY id DESC LIMIT 25
                """,
                (incident_key, title, title),
            ).fetchall()
        if not rows:
            return None
        total = len(rows)
        recovered = [r for r in rows if r["status"] == "RECOVERED"]
        mttrs = [float(r["mttr_seconds"]) for r in recovered if r["mttr_seconds"] is not None]
        best_action = next((r["action_id"] for r in recovered if r["action_id"]), None)
        return {
            "seen_before": total,
            "recovered_count": len(recovered),
            "success_rate_pct": round((len(recovered) / total) * 100, 1) if total else 0.0,
            "avg_mttr_seconds": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
            "recommended_action": best_action,
            "last_seen_at": rows[0]["detected_at"],
        }

    def analytics(self, limit: int = 20) -> dict:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
            recovered = conn.execute("SELECT COUNT(*) FROM incidents WHERE status = 'RECOVERED'").fetchone()[0]
            suppressed = conn.execute("SELECT COALESCE(SUM(suppressed_count), 0) FROM incidents").fetchone()[0]
            avg_mttr_row = conn.execute(
                "SELECT AVG(mttr_seconds) FROM incidents WHERE status = 'RECOVERED' AND mttr_seconds IS NOT NULL"
            ).fetchone()[0]
            top_rows = conn.execute(
                """
                SELECT title, COUNT(*) AS cnt,
                       SUM(CASE WHEN status = 'RECOVERED' THEN 1 ELSE 0 END) AS ok_cnt,
                       ROUND(AVG(CASE WHEN status = 'RECOVERED' THEN mttr_seconds END), 2) AS avg_mttr
                FROM incidents
                GROUP BY title
                ORDER BY cnt DESC
                LIMIT 5
                """
            ).fetchall()
            recent_rows = conn.execute(
                """
                SELECT id, incident_key, title, host, severity, source, tier, action_id, plan_id,
                       status, suppressed_count, detected_at, resolved_at, mttr_seconds, summary
                FROM incidents
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return {
            "total_incidents": total,
            "recovered_incidents": recovered,
            "recovery_rate_pct": round((recovered / total) * 100, 1) if total else 0.0,
            "avg_mttr_seconds": round(float(avg_mttr_row), 2) if avg_mttr_row is not None else None,
            "suppressed_alerts_total": int(suppressed or 0),
            "top_recurring": [dict(r) for r in top_rows],
            "recent": [dict(r) for r in recent_rows],
        }
