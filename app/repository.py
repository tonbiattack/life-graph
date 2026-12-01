"""Event storage, deduplication and read queries."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from .timeutil import iso_jst, now_jst, today_jst


@dataclass
class Event:
    source: str
    external_id: str
    event_type: str
    day: str
    title: str
    summary: str = ""
    occurred_at: str | None = None
    time_known: bool = False
    metadata: dict = field(default_factory=dict)
    source_ref: str | None = None
    priority: int = 0

    def content_hash(self) -> str:
        payload = {
            "event_type": self.event_type,
            "occurred_at": self.occurred_at,
            "time_known": self.time_known,
            "day": self.day,
            "title": self.title,
            "summary": self.summary,
            "metadata": self.metadata,
            "source_ref": self.source_ref,
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0

    @property
    def written(self) -> int:
        return self.inserted + self.updated


def _json_dumps(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _row_to_event_dict(row) -> dict:
    try:
        metadata = json.loads(row["metadata"]) if row["metadata"] else {}
    except (TypeError, ValueError):
        metadata = {}
    return {
        "id": row["id"],
        "source": row["source"],
        "external_id": row["external_id"],
        "event_type": row["event_type"],
        "occurred_at": row["occurred_at"],
        "time_known": bool(row["time_known"]),
        "day": row["day"],
        "title": row["title"],
        "summary": row["summary"] or "",
        "metadata": metadata,
        "source_ref": row["source_ref"],
        "priority": row["priority"],
        "first_seen_at": row["first_seen_at"],
        "updated_at": row["updated_at"],
    }


def upsert_events(conn, events: Iterable[Event]) -> UpsertStats:
    """Insert or update events idempotently.

    ``priority`` protects richer sources from being overwritten by a thinner
    ingest route: Garmin's Drive export (priority 30) wins over the legacy
    direct sync (priority 10), and manual data (100) wins over everything.
    Equal priorities may update: that is how an edited conversation summary is
    reflected on the next sync.
    """
    stats = UpsertStats()
    now = iso_jst(now_jst())

    for event in events:
        if not event.day or not event.title:
            stats.skipped += 1
            continue
        digest = event.content_hash()
        row = conn.execute(
            "SELECT id, priority, content_hash FROM events WHERE source = ? AND external_id = ?",
            (event.source, event.external_id),
        ).fetchone()

        if row is None:
            conn.execute(
                """
                INSERT INTO events(
                    source, external_id, event_type, occurred_at, time_known, day,
                    title, summary, metadata, source_ref, content_hash, priority,
                    first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.source,
                    event.external_id,
                    event.event_type,
                    event.occurred_at,
                    1 if event.time_known else 0,
                    event.day,
                    event.title,
                    event.summary,
                    _json_dumps(event.metadata),
                    event.source_ref,
                    digest,
                    event.priority,
                    now,
                    now,
                ),
            )
            stats.inserted += 1
            continue

        if row["priority"] > event.priority:
            stats.skipped += 1
            continue
        if row["content_hash"] == digest:
            stats.unchanged += 1
            continue

        conn.execute(
            """
            UPDATE events SET
                event_type = ?, occurred_at = ?, time_known = ?, day = ?,
                title = ?, summary = ?, metadata = ?, source_ref = ?,
                content_hash = ?, priority = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                event.event_type,
                event.occurred_at,
                1 if event.time_known else 0,
                event.day,
                event.title,
                event.summary,
                _json_dumps(event.metadata),
                event.source_ref,
                digest,
                event.priority,
                now,
                row["id"],
            ),
        )
        stats.updated += 1

    conn.commit()
    return stats


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_filters(
    start: str | None,
    end: str | None,
    sources: Iterable[str] | None,
    types: Iterable[str] | None,
    q: str | None,
) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    if start:
        clauses.append("day >= ?")
        params.append(start)
    if end:
        clauses.append("day <= ?")
        params.append(end)
    source_list = [s for s in (sources or []) if s]
    if source_list:
        clauses.append(f"source IN ({','.join('?' for _ in source_list)})")
        params.extend(source_list)
    type_list = [t for t in (types or []) if t]
    if type_list:
        clauses.append(f"event_type IN ({','.join('?' for _ in type_list)})")
        params.extend(type_list)
    if q:
        needle = f"%{_escape_like(q.strip())}%"
        clauses.append(
            "(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\' OR metadata LIKE ? ESCAPE '\\')"
        )
        params.extend([needle, needle, needle])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def query_events(
    conn,
    start: str | None = None,
    end: str | None = None,
    sources: Iterable[str] | None = None,
    types: Iterable[str] | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict], int]:
    where, params = _build_filters(start, end, sources, types, q)
    total = conn.execute(f"SELECT COUNT(*) AS n FROM events {where}", params).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT * FROM events {where}
        ORDER BY day DESC,
                 CASE WHEN occurred_at IS NULL THEN 1 ELSE 0 END ASC,
                 occurred_at DESC,
                 priority DESC,
                 id DESC
        LIMIT ? OFFSET ?
        """,
        [*params, max(0, limit), max(0, offset)],
    ).fetchall()
    return [_row_to_event_dict(row) for row in rows], int(total)


def get_event(conn, event_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    return _row_to_event_dict(row) if row else None


def daily_counts(
    conn,
    start: str | None = None,
    end: str | None = None,
    sources: Iterable[str] | None = None,
) -> list[dict]:
    where, params = _build_filters(start, end, sources, None, None)
    rows = conn.execute(
        f"SELECT day, source, COUNT(*) AS n FROM events {where} GROUP BY day, source ORDER BY day",
        params,
    ).fetchall()
    days: dict[str, dict] = {}
    for row in rows:
        entry = days.setdefault(row["day"], {"day": row["day"], "count": 0, "by_source": {}})
        entry["count"] += int(row["n"])
        entry["by_source"][row["source"]] = int(row["n"])
    return list(days.values())


def aggregate_events(
    conn,
    start: str | None = None,
    end: str | None = None,
    sources: Iterable[str] | None = None,
    granularity: str = "week",
) -> list[dict]:
    """Group event counts into ISO week or calendar month buckets.

    The bucket boundaries are computed in Python so they are independent of the
    SQLite build's ``strftime`` support and follow the same JST day keys used by
    the timeline.  Weeks start on Monday.
    """
    if granularity not in {"week", "month"}:
        raise ValueError("granularity must be 'week' or 'month'")

    from datetime import timedelta

    where, params = _build_filters(start, end, sources, None, None)
    rows = conn.execute(
        f"SELECT day, source, COUNT(*) AS n FROM events {where} GROUP BY day, source ORDER BY day",
        params,
    ).fetchall()
    buckets: dict[str, dict] = {}
    for row in rows:
        try:
            day = date.fromisoformat(row["day"])
        except ValueError:
            continue
        if granularity == "week":
            bucket_start = day - timedelta(days=day.weekday())
            iso = bucket_start.isocalendar()
            key = f"{iso.year}-W{iso.week:02d}"
            bucket_end = bucket_start + timedelta(days=6)
        else:
            bucket_start = day.replace(day=1)
            key = bucket_start.strftime("%Y-%m")
            next_month = (bucket_start.replace(day=28) + timedelta(days=4)).replace(day=1)
            bucket_end = next_month - timedelta(days=1)
        entry = buckets.setdefault(
            key,
            {
                "bucket": key,
                "start": bucket_start.isoformat(),
                "end": bucket_end.isoformat(),
                "count": 0,
                "by_source": {},
            },
        )
        entry["count"] += int(row["n"])
        entry["by_source"][row["source"]] = entry["by_source"].get(row["source"], 0) + int(row["n"])
    return [buckets[key] for key in sorted(buckets)]


def source_totals(
    conn,
    start: str | None = None,
    end: str | None = None,
    sources: Iterable[str] | None = None,
) -> list[dict]:
    where, params = _build_filters(start, end, sources, None, None)
    rows = conn.execute(
        f"""
        SELECT source, event_type, COUNT(*) AS n
        FROM events {where}
        GROUP BY source, event_type
        ORDER BY source, n DESC
        """,
        params,
    ).fetchall()
    return [{"source": r["source"], "event_type": r["event_type"], "count": int(r["n"])} for r in rows]


def summary(
    conn,
    start: str | None = None,
    end: str | None = None,
    sources: Iterable[str] | None = None,
) -> dict:
    where, params = _build_filters(start, end, sources, None, None)
    total = conn.execute(f"SELECT COUNT(*) AS n FROM events {where}", params).fetchone()["n"]
    active_days = conn.execute(
        f"SELECT COUNT(DISTINCT day) AS n FROM events {where}", params
    ).fetchone()["n"]
    by_source = {
        row["source"]: int(row["n"])
        for row in conn.execute(
            f"SELECT source, COUNT(*) AS n FROM events {where} GROUP BY source", params
        ).fetchall()
    }
    by_type = {
        row["event_type"]: int(row["n"])
        for row in conn.execute(
            f"SELECT event_type, COUNT(*) AS n FROM events {where} GROUP BY event_type", params
        ).fetchall()
    }
    source_list = [s for s in (sources or []) if s]
    if source_list and "garmin" not in source_list:
        garmin_metrics = {
            "avg_sleep_hours": None,
            "avg_steps": None,
            "avg_resting_hr": None,
            "days_with_sleep": 0,
            "days_with_steps": 0,
            "days_with_resting_hr": 0,
        }
    else:
        garmin_metrics = garmin_metric_summary(conn, start, end)
    return {
        "start": start,
        "end": end,
        "total_events": int(total),
        "active_days": int(active_days),
        "by_source": by_source,
        "by_type": by_type,
        "garmin_metrics": garmin_metrics,
    }


def garmin_metric_summary(conn, start: str | None, end: str | None) -> dict:
    clauses = []
    params: list = []
    if start:
        clauses.append("date >= ?")
        params.append(start)
    if end:
        clauses.append("date <= ?")
        params.append(end)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    row = conn.execute(
        f"""
        SELECT
            AVG(sleep) AS avg_sleep,
            AVG(steps) AS avg_steps,
            AVG(resting_hr) AS avg_resting_hr,
            COUNT(sleep) AS sleep_days,
            COUNT(steps) AS step_days,
            COUNT(resting_hr) AS hr_days
        FROM daily_metrics {where}
        """,
        params,
    ).fetchone()

    def rounded(value):
        return round(float(value), 2) if value is not None else None

    return {
        "avg_sleep_hours": rounded(row["avg_sleep"]),
        "avg_steps": rounded(row["avg_steps"]),
        "avg_resting_hr": rounded(row["avg_resting_hr"]),
        "days_with_sleep": int(row["sleep_days"] or 0),
        "days_with_steps": int(row["step_days"] or 0),
        "days_with_resting_hr": int(row["hr_days"] or 0),
    }


def upsert_daily_metrics(
    conn,
    day: str,
    *,
    sleep: float | None = None,
    steps: int | None = None,
    resting_hr: int | None = None,
) -> None:
    """Merge Garmin values without erasing manual mood/deep-work data."""
    if sleep is None and steps is None and resting_hr is None:
        return
    conn.execute(
        """
        INSERT INTO daily_metrics(date, sleep, steps, resting_hr)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
            sleep = COALESCE(excluded.sleep, daily_metrics.sleep),
            steps = COALESCE(excluded.steps, daily_metrics.steps),
            resting_hr = COALESCE(excluded.resting_hr, daily_metrics.resting_hr)
        """,
        (day, sleep, steps, resting_hr),
    )


def recent_sync_runs(conn, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (max(1, limit),)
    ).fetchall()
    return [dict(row) for row in rows]


def source_states(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM source_state ORDER BY source").fetchall()
    return [dict(row) for row in rows]


def record_source_state(
    conn,
    source: str,
    status: str,
    *,
    cursor: str | None = None,
    error: str | None = None,
    success: bool = False,
) -> None:
    now = iso_jst(now_jst())
    conn.execute(
        """
        INSERT INTO source_state(source, status, last_attempt_at, last_success_at, cursor, last_error)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            status = excluded.status,
            last_attempt_at = excluded.last_attempt_at,
            last_success_at = COALESCE(excluded.last_success_at, source_state.last_success_at),
            cursor = COALESCE(excluded.cursor, source_state.cursor),
            last_error = excluded.last_error
        """,
        (source, status, now, now if success else None, cursor, error),
    )


def start_sync_run(conn, source: str, since: str | None) -> int:
    cursor = conn.execute(
        """
        INSERT INTO sync_runs(source, started_at, status, since_arg)
        VALUES (?, ?, 'running', ?)
        """,
        (source, iso_jst(now_jst()), since),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_sync_run(
    conn,
    run_id: int,
    status: str,
    *,
    seen: int = 0,
    written: int = 0,
    skipped: int = 0,
    error: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE sync_runs SET finished_at = ?, status = ?, items_seen = ?,
            items_written = ?, items_skipped = ?, error = ?
        WHERE id = ?
        """,
        (iso_jst(now_jst()), status, seen, written, skipped, error, run_id),
    )
    conn.commit()


def resolve_since(
    conn,
    source: str,
    since: str | None,
    default_days: int,
    today: date | None = None,
) -> str:
    """Return a ``YYYY-MM-DD`` lower bound for a sync.

    Explicit values win.  Otherwise resume from the last successful cursor with
    a small overlap so late-arriving data is not lost.
    """
    if since:
        return since
    row = conn.execute("SELECT cursor FROM source_state WHERE source = ?", (source,)).fetchone()
    today = today or today_jst()
    if row and row["cursor"]:
        try:
            cursor = date.fromisoformat(row["cursor"][:10])
            from datetime import timedelta

            return (cursor - timedelta(days=3)).isoformat()
        except ValueError:
            pass
    from datetime import timedelta

    return (today - timedelta(days=max(0, default_days))).isoformat()
