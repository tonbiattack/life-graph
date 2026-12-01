"""Direct Garmin Connect sync (legacy, optional).

The recommended path is the Markdown export written by garmin-mcp
(``LIFEGRAPH_GARMIN_DRIVE_DIR``), which carries sleep, steps, resting heart
rate and activities.  This module stays for installations that only have
Garmin Connect credentials.

It writes:
* a day-level ``garmin_direct`` event with priority 10, so the richer Drive
  export (priority 30) always wins when both are enabled;
* ``daily_metrics`` through a COALESCE merge, so ``mood`` / ``deepwork`` are no
  longer erased.
"""

from __future__ import annotations

import os

from app.db import get_conn, init_db
from app.repository import Event, upsert_daily_metrics, upsert_events
from app.timeutil import today_jst

SOURCE = "garmin"
PRIORITY = 10

EMAIL = os.getenv("GARMIN_EMAIL")
PASSWORD = os.getenv("GARMIN_PASSWORD")


def fetch_today(client=None) -> tuple[str, int | None, float | None]:
    if client is None:
        from garminconnect import Garmin  # imported lazily: optional dependency

        client = Garmin(EMAIL, PASSWORD)
        client.login()

    today = today_jst().isoformat()

    steps_data = client.get_steps_data(today) or []
    steps = int(steps_data[0]["steps"]) if steps_data else None

    sleep_data = client.get_sleep_data(today) or {}
    seconds = (sleep_data.get("dailySleepDTO") or {}).get("sleepTimeSeconds")
    sleep_hours = round(seconds / 3600, 2) if seconds else None
    return today, steps, sleep_hours


def sync(client=None) -> dict:
    day, steps, sleep_hours = fetch_today(client)

    init_db()
    conn = get_conn()
    # The Drive export is the richer source. If it already produced today's
    # event, do not let the direct sync overwrite its daily_metrics values.
    drive_row = conn.execute(
        "SELECT 1 FROM events WHERE source = ? AND external_id = ?",
        (SOURCE, f"daily:{day}"),
    ).fetchone()
    if drive_row is None:
        upsert_daily_metrics(conn, day, sleep=sleep_hours, steps=steps)

    title_parts = []
    if steps is not None:
        title_parts.append(f"歩数 {steps:,}")
    if sleep_hours is not None:
        title_parts.append(f"睡眠 {sleep_hours:.1f} h")

    if title_parts and drive_row is None:
        event = Event(
            source=SOURCE,
            external_id=f"direct:{day}",
            event_type="garmin_direct",
            day=day,
            title="Garmin 直接同期 " + "・".join(title_parts),
            summary="garminconnect から取得した日次の値（睡眠・歩数のみ）",
            occurred_at=None,
            time_known=False,
            metadata={"route": "direct", "steps": steps, "sleep_hours": sleep_hours},
            source_ref="garminconnect",
            priority=PRIORITY,
        )
        upsert_events(conn, [event])

    conn.commit()
    conn.close()
    return {"day": day, "steps": steps, "sleep_hours": sleep_hours}


if __name__ == "__main__":
    print(sync())
