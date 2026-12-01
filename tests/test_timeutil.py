from __future__ import annotations

from datetime import datetime, timezone

from app.timeutil import (
    day_of,
    iso_jst,
    normalize_day,
    parse_iso,
    parse_local_timestamp,
)


def test_parse_iso_converts_utc_to_jst():
    moment = parse_iso("2026-11-30T23:30:00Z")
    assert moment is not None
    assert moment.utcoffset().total_seconds() == 9 * 3600
    assert day_of(moment) == "2026-12-01"


def test_parse_iso_accepts_offset_and_date_only():
    assert parse_iso("2026-11-30T07:12:33+09:00").hour == 7
    assert parse_iso("2026-11-30").hour == 0
    assert parse_iso("not a date") is None
    assert parse_iso(None) is None


def test_iso_jst_keeps_offset():
    value = datetime(2026, 11, 30, 7, 12, 33, tzinfo=timezone.utc)
    assert iso_jst(value) == "2026-11-30T16:12:33+09:00"


def test_naive_local_timestamp_is_jst_not_utc():
    moment = parse_local_timestamp("2026-11-30 07:12:33")
    assert moment is not None
    assert iso_jst(moment) == "2026-11-30T07:12:33+09:00"


def test_parse_local_timestamp_rejects_placeholder():
    assert parse_local_timestamp("—") is None
    assert parse_local_timestamp(None) is None


def test_normalize_day_accepts_iso_and_rejects_garbage():
    assert normalize_day("2026-11-30") == "2026-11-30"
    assert normalize_day("2026-11-30T23:00:00Z") == "2026-12-01"
    assert normalize_day("2026-13-01") is None
    assert normalize_day("November 30") is None
