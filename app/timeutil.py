"""Time helpers.

All calendar days in LifeGraph are JST dates.  Events whose real clock time is
unknown (daily summaries such as Garmin's daily file or an AI conversation
summary) keep ``occurred_at = None`` and are stored as a day only.  We never
invent a timestamp for them.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo

try:  # Windows Python ships no tz database; fall back to the fixed JST offset.
    from zoneinfo import ZoneInfo

    JST: tzinfo = ZoneInfo("Asia/Tokyo")
except Exception:  # pragma: no cover - depends on the platform
    JST = timezone(timedelta(hours=9), "JST")


def now_jst() -> datetime:
    return datetime.now(JST)


def to_jst(value: datetime) -> datetime:
    if value.tzinfo is None:
        # A naive timestamp from a Garmin export is local time in the export's
        # timezone (JST for this project), not UTC.
        return value.replace(tzinfo=JST)
    return value.astimezone(JST)


def iso_jst(value: datetime) -> str:
    return to_jst(value).replace(microsecond=0).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp or date.  Returns an aware datetime."""
    if not value:
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return to_jst(parsed)


def parse_local_timestamp(value: str | None, tz: tzinfo = JST) -> datetime | None:
    """Parse Garmin's ``2026-11-30 07:12:33`` (local, no offset)."""
    if not value:
        return None
    text = value.strip()
    if not text or text in {"—", "-"}:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return parse_iso(text)


def day_of(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = parse_iso(value)
        return parsed.date().isoformat() if parsed else None
    return to_jst(value).date().isoformat()


def today_jst() -> date:
    return now_jst().date()


def normalize_day(value: str | None) -> str | None:
    """Accept ``YYYY-MM-DD`` (and ISO timestamps) and return the JST day."""
    if not value:
        return None
    text = value.strip()
    if len(text) == 10:
        try:
            date.fromisoformat(text)
            return text
        except ValueError:
            return None
    return day_of(text)
