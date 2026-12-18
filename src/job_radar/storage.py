"""SQLite persistence for search runs, deduplicated jobs, analyses, and webhook idempotency."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job_radar.schemas import SearchResponse

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS search_runs (
    run_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    keywords TEXT NOT NULL,
    analysis_mode TEXT NOT NULL,
    total_fetched INTEGER NOT NULL,
    total_deduplicated INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs_catalog (
    job_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL,
    remote INTEGER NOT NULL,
    url TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    bm25_score REAL NOT NULL,
    skill_score REAL NOT NULL,
    rrf_score REAL NOT NULL,
    fit_score INTEGER,
    verdict TEXT,
    analysis_json TEXT,
    FOREIGN KEY (run_id) REFERENCES search_runs(run_id),
    FOREIGN KEY (job_id) REFERENCES jobs_catalog(job_id)
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    idempotency_key TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    run_id TEXT NOT NULL,
    received_at TEXT NOT NULL
);
"""


class JobRadarStorage:
    """Lightweight SQLite store with deterministic schema initialization."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def save_search_run(self, response: SearchResponse) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO search_runs
                (run_id, correlation_id, keywords, analysis_mode, total_fetched, total_deduplicated, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    response.run_id,
                    response.correlation_id,
                    response.keywords,
                    response.analysis_mode,
                    response.total_fetched,
                    response.total_deduplicated,
                    response.created_at,
                ),
            )
            for item in response.results:
                j = item.job
                conn.execute(
                    """
                    INSERT INTO jobs_catalog
                    (job_id, source, title, company, location, remote, url, tags_json, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id) DO UPDATE SET
                        title=excluded.title,
                        location=excluded.location,
                        last_seen_at=excluded.last_seen_at
                    """,
                    (
                        j.id,
                        j.source,
                        j.title,
                        j.company,
                        j.location,
                        1 if j.remote else 0,
                        j.url,
                        json.dumps(j.tags, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO run_results
                    (run_id, job_id, bm25_score, skill_score, rrf_score, fit_score, verdict, analysis_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        response.run_id,
                        j.id,
                        item.bm25_score,
                        item.skill_score,
                        item.rrf_score,
                        item.analysis.fit_score if item.analysis else None,
                        item.analysis.verdict if item.analysis else None,
                        item.analysis.model_dump_json() if item.analysis else None,
                    ),
                )

    def list_recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, correlation_id, keywords, analysis_mode, total_fetched, total_deduplicated, created_at
                FROM search_runs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_webhook_delivery(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT idempotency_key, event_type, run_id, received_at FROM webhook_deliveries WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return dict(row) if row else None

    def record_webhook_delivery(self, idempotency_key: str, event_type: str, run_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO webhook_deliveries (idempotency_key, event_type, run_id, received_at)
                VALUES (?, ?, ?, ?)
                """,
                (idempotency_key, event_type, run_id, datetime.now(timezone.utc).isoformat()),
            )
