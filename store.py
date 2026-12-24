from __future__ import annotations
"""
Shared state store: dedup tracking + a simple event log for digest queries.
One SQLite file, one table for "notified events" (avoid re-alerting), one for
a rolling raw event log (used for digest generation and cluster/trend detection).
"""
import sqlite3
import time
from contextlib import contextmanager

from config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS digest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ran_at REAL NOT NULL,
    period_start REAL NOT NULL,
    period_end REAL NOT NULL,
    events_summarized INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS notified_events (
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    last_tier TEXT NOT NULL,
    last_value TEXT,          -- e.g. magnitude, AQI, etc, to detect material changes
    first_seen REAL NOT NULL,
    last_notified REAL NOT NULL,
    PRIMARY KEY (source, event_id)
);

CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    url TEXT,
    lat REAL,
    lon REAL,
    magnitude REAL,
    occurred_at REAL NOT NULL,
    logged_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_log_source_time ON event_log(source, occurred_at);
"""


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)


def get_last_notification(source: str, event_id: str):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM notified_events WHERE source = ? AND event_id = ?",
            (source, event_id),
        ).fetchone()
        return dict(row) if row else None


def record_notification(source: str, event_id: str, tier: str, value: str = None):
    now = time.time()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT first_seen FROM notified_events WHERE source = ? AND event_id = ?",
            (source, event_id),
        ).fetchone()
        first_seen = existing["first_seen"] if existing else now
        conn.execute(
            """
            INSERT INTO notified_events (source, event_id, last_tier, last_value, first_seen, last_notified)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, event_id) DO UPDATE SET
                last_tier=excluded.last_tier,
                last_value=excluded.last_value,
                last_notified=excluded.last_notified
            """,
            (source, event_id, tier, value, first_seen, now),
        )


def is_event_logged(source: str, event_id: str) -> bool:
    """Returns True if this (source, event_id) pair has already been logged."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM event_log WHERE source = ? AND event_id = ? LIMIT 1",
            (source, event_id),
        ).fetchone()
        return row is not None


def log_event(source, event_id, tier, title, summary, url, lat, lon, magnitude, occurred_at):
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO event_log (source, event_id, tier, title, summary, url, lat, lon, magnitude, occurred_at, logged_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (source, event_id, tier, title, summary, url, lat, lon, magnitude, occurred_at, time.time()),
        )


def get_last_digest_run() -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM digest_runs ORDER BY ran_at DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None


def record_digest_run(period_start: float, period_end: float, events_summarized: int):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO digest_runs (ran_at, period_start, period_end, events_summarized) VALUES (?, ?, ?, ?)",
            (time.time(), period_start, period_end, events_summarized),
        )


def get_events_since(source: str, since_epoch: float):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM event_log WHERE source = ? AND occurred_at >= ? ORDER BY occurred_at DESC",
            (source, since_epoch),
        ).fetchall()
        return [dict(r) for r in rows]
