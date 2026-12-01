"""SQLite schema and connection helpers.

The legacy ``daily_metrics`` table is kept so the existing chart pipeline
keeps working.  New data is written to ``events``, a source-agnostic event
store keyed by ``(source, external_id)`` so that re-syncing is idempotent.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB = "data/life.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_metrics(
    date TEXT PRIMARY KEY,
    sleep REAL,
    steps INTEGER,
    resting_hr INTEGER,
    mood INTEGER,
    deepwork REAL
);

CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT,
    time_known INTEGER NOT NULL DEFAULT 0 CHECK(time_known IN (0, 1)),
    day TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    source_ref TEXT,
    content_hash TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_events_day ON events(day);
CREATE INDEX IF NOT EXISTS idx_events_occurred ON events(occurred_at);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);
CREATE INDEX IF NOT EXISTS idx_events_source_day ON events(source, day);

CREATE TABLE IF NOT EXISTS source_state(
    source TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'never',
    last_attempt_at TEXT,
    last_success_at TEXT,
    cursor TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS sync_runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    items_seen INTEGER NOT NULL DEFAULT 0,
    items_written INTEGER NOT NULL DEFAULT 0,
    items_skipped INTEGER NOT NULL DEFAULT 0,
    since_arg TEXT,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_sync_runs_source ON sync_runs(source, id);
"""


def db_path() -> Path:
    return Path(os.getenv("LIFEGRAPH_DB", DEFAULT_DB)).expanduser()


def get_conn(path: str | Path | None = None) -> sqlite3.Connection:
    target = Path(path) if path is not None else db_path()
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path: str | Path | None = None) -> None:
    conn = get_conn(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
