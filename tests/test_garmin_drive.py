from __future__ import annotations

from pathlib import Path

from sync.garmin_drive import parse_activity, parse_daily, sync_garmin_drive

DAILY = """---
date: 2026-11-30
timezone: Asia/Tokyo
synced_at: 2026-12-01T00:10:00+09:00
---

# 2026-11-30

## Day

| Metric | Value |
| --- | --- |
| Steps | 8,412 |
| Distance | 6.30 km |
| Resting heart rate | 52 bpm |
| Average stress | 31 |
| Body Battery high / low | 82 / 24 |

## Sleep

| Metric | Value |
| --- | --- |
| Sleep | 7:12:00 |
| Sleep score | 78 (GOOD) |

## HRV

| Metric | Value |
| --- | --- |
| Status | BALANCED |
"""

ACTIVITY = """---
date: 2026-11-30
timezone: Asia/Tokyo
---

# 2026-11-30 — 朝ラン

## Summary

| Metric | Value |
| --- | --- |
| Activity id | 123456789 |
| Type | running |
| Start (local) | 2026-11-30 07:12:33 |
| Distance | 5.20 km |
| Duration | 0:30:00 |
| Average / max heart rate | 150 / 175 bpm |
| Calories | 320 |
"""


def test_parse_daily_extracts_metrics_and_keeps_day_level():
    event = parse_daily(DAILY, Path("2026-11-30.md"))
    assert event is not None
    assert event.external_id == "daily:2026-11-30"
    assert event.event_type == "garmin_daily"
    assert event.occurred_at is None
    assert event.time_known is False
    assert "睡眠 7:12" in event.title
    assert event.metadata["steps"] == 8412
    assert event.metadata["distance_km"] == 6.3
    assert event.metadata["resting_hr"] == 52
    assert event.metadata["sleep_hours"] == 7.2
    assert event.metadata["sleep_score"] == 78
    assert event.metadata["body_battery"] == {"high": 82.0, "low": 24.0}


def test_parse_activity_uses_local_start_time():
    event = parse_activity(ACTIVITY, Path("2026-11-30_123456789.md"))
    assert event is not None
    assert event.external_id == "activity:123456789"
    assert event.event_type == "garmin_activity"
    assert event.title == "朝ラン · 5.20 km"
    assert event.day == "2026-11-30"
    assert event.occurred_at == "2026-11-30T07:12:33+09:00"
    assert event.time_known is True
    assert event.metadata["distance_km"] == 5.2
    assert event.metadata["avg_hr"] == 150
    assert event.metadata["max_hr"] == 175


def _write_export(root: Path) -> None:
    (root / "daily").mkdir(parents=True)
    (root / "activities").mkdir()
    (root / "weekly").mkdir()
    (root / "daily" / "2026-11-30.md").write_text(DAILY, encoding="utf-8")
    (root / "activities" / "2026-11-30_123456789.md").write_text(ACTIVITY, encoding="utf-8")
    # Aggregates must not become events (they would duplicate the daily rows).
    (root / "weekly" / "2026-W49.md").write_text("# Week 49\n", encoding="utf-8")


def test_sync_is_idempotent_and_skips_aggregates(conn, tmp_path, make_config):
    root = tmp_path / "Garmin"
    _write_export(root)
    config = make_config(garmin_drive_dir=root)

    first = sync_garmin_drive(conn, config, "2026-11-01", "2026-11-30")
    assert first.status == "ok"
    assert first.seen == 2
    assert first.written == 2

    second = sync_garmin_drive(conn, config, "2026-11-01", "2026-11-30")
    assert second.status == "ok"
    assert second.written == 0
    assert second.unchanged == 2

    rows = conn.execute("SELECT date, steps, sleep, resting_hr FROM daily_metrics").fetchall()
    assert len(rows) == 1
    assert rows[0]["steps"] == 8412
    assert rows[0]["sleep"] == 7.2
    assert rows[0]["resting_hr"] == 52

    count = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    assert count == 2


def test_sync_respects_date_range(conn, tmp_path, make_config):
    root = tmp_path / "Garmin"
    _write_export(root)
    result = sync_garmin_drive(conn, make_config(garmin_drive_dir=root), "2026-12-01", "2026-12-31")
    assert result.status == "ok"
    assert result.seen == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] == 0


def test_sync_uses_front_matter_date_for_range(conn, tmp_path, make_config):
    root = tmp_path / "Garmin"
    (root / "daily").mkdir(parents=True)
    # File name looks in range, but the authoritative front-matter date is not.
    (root / "daily" / "2026-11-30.md").write_text(
        DAILY.replace("date: 2026-11-30", "date: 2026-10-15"), encoding="utf-8"
    )
    result = sync_garmin_drive(
        conn, make_config(garmin_drive_dir=root), "2026-11-01", "2026-11-30"
    )
    assert result.status == "ok"
    assert result.seen == 1
    assert result.written == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM daily_metrics").fetchone()["n"] == 0


def test_sync_without_config_is_skipped(conn, make_config):
    result = sync_garmin_drive(conn, make_config(garmin_drive_dir=None), "2026-11-01", "2026-11-30")
    assert result.status == "skipped"
    assert "未設定" in (result.error or "")


def test_sync_with_missing_directory_fails(conn, tmp_path, make_config):
    result = sync_garmin_drive(
        conn, make_config(garmin_drive_dir=tmp_path / "missing"), "2026-11-01", "2026-11-30"
    )
    assert result.status == "failed"
    assert "見つかりません" in (result.error or "")
