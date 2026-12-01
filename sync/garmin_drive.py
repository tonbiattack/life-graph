"""Garmin adapter for the Markdown export written by garmin-mcp.

Layout (Google Drive ``Garmin`` folder)::

    daily/YYYY-MM-DD.md
    activities/YYYY-MM-DD_<activity-id>.md

Only day files and activity files become events.  Weekly/monthly files are
aggregates and would duplicate the daily events, so they are ignored.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from app.db import get_conn
from app.repository import Event, upsert_daily_metrics, upsert_events
from app.timeutil import JST, iso_jst, normalize_day, parse_local_timestamp

from .base import SyncResult
from .md import (
    clean_text,
    duration_hours,
    duration_seconds,
    find_section,
    first_table,
    format_duration,
    integer,
    km,
    number,
    pair,
    split_front_matter,
)

SOURCE = "garmin"
PRIORITY = 30
_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_ACTIVITY_NAME = re.compile(r"\s+[—–-]\s+")


def _short_hours(seconds: int | None) -> str | None:
    if not seconds or seconds <= 0:
        return None
    hours, rest = divmod(int(seconds), 3600)
    minutes = rest // 60
    return f"{hours}:{minutes:02d}"


def _day_from_path(path: Path) -> str | None:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", path.stem)
    return normalize_day(match.group(1)) if match else None


def parse_daily(text: str, path: Path) -> Event | None:
    meta, body = split_front_matter(text)
    day = normalize_day(meta.get("date")) or _day_from_path(path)
    if not day:
        return None

    day_map = (first_table(find_section(body, "Day")).as_map() if first_table(find_section(body, "Day")) else {})
    sleep_map = (
        first_table(find_section(body, "Sleep")).as_map()
        if first_table(find_section(body, "Sleep"))
        else {}
    )

    steps = integer(day_map.get("Steps"))
    distance_km = km(day_map.get("Distance"))
    resting_hr = integer(day_map.get("Resting heart rate"))
    avg_stress = integer(day_map.get("Average stress"))
    battery = pair(day_map.get("Body Battery high / low"))

    sleep_seconds = duration_seconds(sleep_map.get("Sleep"))
    sleep_hours = duration_hours(sleep_map.get("Sleep"))
    sleep_score = integer(sleep_map.get("Sleep score"))

    title_parts: list[str] = []
    short_sleep = _short_hours(sleep_seconds)
    if short_sleep:
        title_parts.append(f"睡眠 {short_sleep}")
    if steps is not None:
        title_parts.append(f"歩数 {steps:,}")
    title = "・".join(title_parts) if title_parts else f"Garmin 日次 {day}"

    summary_parts: list[str] = []
    if distance_km is not None:
        summary_parts.append(f"距離 {distance_km:.2f} km")
    if sleep_score is not None:
        summary_parts.append(f"睡眠スコア {sleep_score}")
    if resting_hr is not None:
        summary_parts.append(f"安静時HR {resting_hr} bpm")
    if avg_stress is not None:
        summary_parts.append(f"平均ストレス {avg_stress}")
    summary = "・".join(summary_parts)

    metadata = {
        "date": day,
        "steps": steps,
        "distance_km": distance_km,
        "resting_hr": resting_hr,
        "avg_stress": avg_stress,
        "sleep_hours": sleep_hours,
        "sleep_seconds": sleep_seconds,
        "sleep_score": sleep_score,
        "body_battery": {"high": battery[0], "low": battery[1]} if battery else None,
        "file": path.name,
        "day_metrics": day_map,
        "sleep_metrics": sleep_map,
    }

    return Event(
        source=SOURCE,
        external_id=f"daily:{day}",
        event_type="garmin_daily",
        day=day,
        title=title,
        summary=summary,
        occurred_at=None,
        time_known=False,
        metadata=metadata,
        source_ref=f"Garmin/daily/{path.name}",
        priority=PRIORITY,
    )


def parse_activity(text: str, path: Path) -> Event | None:
    meta, body = split_front_matter(text)
    fallback_day = normalize_day(meta.get("date")) or _day_from_path(path)

    table = first_table(find_section(body, "Summary"))
    values = table.as_map() if table else {}

    activity_id = clean_text(values.get("Activity id"))
    if not activity_id or activity_id == "—":
        activity_id = path.stem.split("_", 1)[-1] if "_" in path.stem else path.stem

    start_local = parse_local_timestamp(values.get("Start (local)"), JST)
    if start_local is not None:
        occurred_at = iso_jst(start_local)
        day = start_local.date().isoformat()
        time_known = True
    else:
        occurred_at = None
        day = fallback_day
        time_known = False
    if not day:
        return None

    heading_match = _H1.search(body)
    heading = clean_text(heading_match.group(1)) if heading_match else ""
    name = heading
    name_match = _ACTIVITY_NAME.split(heading, maxsplit=1)
    if len(name_match) == 2 and name_match[1].strip():
        name = name_match[1].strip()

    activity_type = clean_text(values.get("Type"))
    distance_km = km(values.get("Distance"))
    duration = duration_seconds(values.get("Duration"))
    heart_rates = pair(values.get("Average / max heart rate"))
    avg_hr = int(round(heart_rates[0])) if heart_rates else None
    max_hr = int(round(heart_rates[1])) if heart_rates else None
    calories = integer(values.get("Calories"))

    if not name or name == "—":
        name = f"{activity_type or 'Activity'} {distance_km:.2f} km" if distance_km else activity_type
    title = name
    if distance_km is not None and "km" not in title:
        title = f"{title} · {distance_km:.2f} km"
    title = title[:120] if title else f"Garmin アクティビティ {day}"

    summary_parts = []
    if activity_type and activity_type != "—":
        summary_parts.append(activity_type)
    if distance_km is not None:
        summary_parts.append(f"{distance_km:.2f} km")
    if duration:
        summary_parts.append(format_duration(duration))
    if avg_hr:
        summary_parts.append(f"平均HR {avg_hr} bpm")

    metadata = {
        "activity_id": activity_id,
        "type": activity_type,
        "start_local": values.get("Start (local)"),
        "distance_km": distance_km,
        "duration_seconds": duration,
        "avg_hr": avg_hr,
        "max_hr": max_hr,
        "calories": calories,
        "file": path.name,
        "summary_fields": values,
    }

    return Event(
        source=SOURCE,
        external_id=f"activity:{activity_id}",
        event_type="garmin_activity",
        day=day,
        title=title,
        summary="・".join(summary_parts),
        occurred_at=occurred_at,
        time_known=time_known,
        metadata=metadata,
        source_ref=f"Garmin/activities/{path.name}",
        priority=PRIORITY,
    )


def _in_range(day: str | None, since: str | None, until: str | None) -> bool:
    if not day:
        return False
    if since and day < since:
        return False
    if until and day > until:
        return False
    return True


def sync_garmin_drive(conn, cfg, since: str | None, until: str | None) -> SyncResult:
    root = cfg.garmin_drive_dir
    result = SyncResult(source=SOURCE, status="ok", since=since, until=until)
    if root is None:
        result.status = "skipped"
        result.error = "LIFEGRAPH_GARMIN_DRIVE_DIR が未設定です"
        return result
    if not root.exists():
        result.status = "failed"
        result.error = f"Garmin Drive フォルダが見つかりません: {root}"
        return result

    daily_dir = root / "daily" if (root / "daily").is_dir() else root
    activities_dir = root / "activities"

    events: list[Event] = []
    daily_files = sorted(daily_dir.glob("*.md")) if daily_dir.is_dir() else []
    activity_files = sorted(activities_dir.glob("*.md")) if activities_dir.is_dir() else []

    for path in daily_files:
        day = _day_from_path(path)
        if not _in_range(day, since, until):
            continue
        result.seen += 1
        try:
            event = parse_daily(path.read_text(encoding="utf-8"), path)
        except (OSError, UnicodeError) as exc:
            result.warnings.append(f"{path.name}: {exc}")
            continue
        if event is None:
            result.warnings.append(f"{path.name}: 日付を特定できませんでした")
            continue
        if not _in_range(event.day, since, until):
            # The front-matter date is authoritative; the filename may differ.
            continue
        events.append(event)
        upsert_daily_metrics(
            conn,
            event.day,
            sleep=event.metadata.get("sleep_hours"),
            steps=event.metadata.get("steps"),
            resting_hr=event.metadata.get("resting_hr"),
        )

    for path in activity_files:
        day = _day_from_path(path)
        if not _in_range(day, since, until):
            continue
        result.seen += 1
        try:
            event = parse_activity(path.read_text(encoding="utf-8"), path)
        except (OSError, UnicodeError) as exc:
            result.warnings.append(f"{path.name}: {exc}")
            continue
        if event is None:
            result.warnings.append(f"{path.name}: アクティビティを解釈できませんでした")
            continue
        if not _in_range(event.day, since, until):
            continue
        events.append(event)

    stats = upsert_events(conn, events)
    conn.commit()
    result.written = stats.written
    result.unchanged = stats.unchanged
    result.skipped = stats.skipped

    if result.warnings:
        result.status = "partial" if events else "failed"
        result.error = result.error or f"{len(result.warnings)} 件のファイルを読み飛ばしました"
    return result


def sync(conn, cfg, since: str | None = None, until: str | None = None) -> SyncResult:
    return sync_garmin_drive(conn, cfg, since, until)
