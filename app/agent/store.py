from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class RunStore:
    """Small SQLite-backed store for run snapshots and event history.

    Runs are stored as JSON payloads so the schema can evolve without
    migrations. Event history is append-only and bounded on load.
    """

    def __init__(self, path: str = "data/runs.db") -> None:
        self.path = Path(path)
        if self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                event_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                UNIQUE (run_id, event_id)
            );
            CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
            """
        )
        self._conn.commit()

    def save_run(self, payload: dict[str, Any]) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO runs (id, status, created_at, updated_at, payload)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        status = excluded.status,
                        updated_at = excluded.updated_at,
                        payload = excluded.payload
                    """,
                    (
                        payload["id"],
                        payload.get("status", "queued"),
                        payload.get("created_at", ""),
                        payload.get("updated_at", ""),
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )
                self._conn.commit()
        except Exception:  # pragma: no cover - persistence must never kill a run
            logger.exception("Failed to persist run %s", payload.get("id"))

    def save_event(self, run_id: str, event: dict[str, Any]) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT OR IGNORE INTO events (run_id, event_id, payload) VALUES (?, ?, ?)",
                    (run_id, event["id"], json.dumps(event, ensure_ascii=False)),
                )
                self._conn.commit()
        except Exception:  # pragma: no cover - persistence must never kill a run
            logger.exception("Failed to persist event for run %s", run_id)

    def load_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        payloads: list[dict[str, Any]] = []
        for (raw,) in reversed(rows):
            try:
                payloads.append(json.loads(raw))
            except Exception:  # pragma: no cover
                logger.warning("Skipping corrupt run payload")
        return payloads

    def load_events(self, run_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT payload FROM (
                    SELECT seq, payload FROM events
                    WHERE run_id = ? ORDER BY seq DESC LIMIT ?
                ) ORDER BY seq ASC
                """,
                (run_id, limit),
            ).fetchall()
        events: list[dict[str, Any]] = []
        for (raw,) in rows:
            try:
                events.append(json.loads(raw))
            except Exception:  # pragma: no cover
                logger.warning("Skipping corrupt event payload for %s", run_id)
        return events

    def close(self) -> None:
        with self._lock:
            self._conn.close()
