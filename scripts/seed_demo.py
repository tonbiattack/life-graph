"""Insert clearly fictional demo events so the UI can be tried without accounts.

Run from the repository root:

    python scripts/seed_demo.py

The script is idempotent: running it twice updates the same rows instead of
duplicating them. Every identifier starts with ``demo/`` and no real health,
conversation, or GitHub data is read.
"""

from __future__ import annotations

import random
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import get_conn, init_db  # noqa: E402
from app.repository import Event, upsert_daily_metrics, upsert_events  # noqa: E402
from app.timeutil import today_jst  # noqa: E402

SOURCES = ("garmin", "ai_context", "github")


def _clock(day, hour: int, minute: int) -> str:
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}:00+09:00"


def build_events(days: int = 30) -> list[Event]:
    rng = random.Random(7)
    today = today_jst()
    events: list[Event] = []

    for offset in range(days):
        day = today - timedelta(days=offset)
        steps = rng.randrange(4200, 12500, 13)
        sleep_minutes = rng.randrange(330, 510, 3)
        sleep = f"{sleep_minutes // 60}:{sleep_minutes % 60:02d}"
        score = rng.randrange(58, 92)
        events.append(
            Event(
                source="garmin",
                external_id=f"demo:garmin-daily:{day.isoformat()}",
                event_type="garmin_daily",
                day=day.isoformat(),
                title=f"睡眠 {sleep}・歩数 {steps:,}",
                summary=f"距離 {rng.uniform(3.1, 9.8):.2f} km・睡眠スコア {score}",
                metadata={
                    "sleep_hours": round(sleep_minutes / 60, 2),
                    "sleep_score": score,
                    "steps": steps,
                    "resting_hr": rng.randrange(48, 63),
                    "demo": True,
                },
                priority=30,
            )
        )

        if offset % 4 == 0:
            events.append(
                Event(
                    source="ai_context",
                    external_id=f"demo:ai:notes-{day.isoformat()}",
                    event_type="conversation_summary",
                    day=day.isoformat(),
                    title=f"{day.isoformat()} 個人データの整理",
                    summary="Garmin と GitHub のデータを1つのタイムラインにまとめる方針を整理した。",
                    metadata={
                        "ai_source": "demo-chat",
                        "decisions": ["日次要約は時刻を作らず日単位で扱う"],
                        "open_questions": ["週次レポートの粒度をどうするか"],
                        "demo": True,
                    },
                    source_ref=f"conversations/demo/{day.isoformat()}.md",
                    priority=20,
                )
            )

        if offset % 3 == 0:
            hour = rng.randrange(9, 21)
            minute = rng.randrange(0, 59, 7)
            events.append(
                Event(
                    source="github",
                    external_id=f"demo:commit:{day.isoformat()}-{hour:02d}{minute:02d}",
                    event_type="commit",
                    day=day.isoformat(),
                    title=f"demo: add timeline filter for {day.isoformat()}",
                    summary=f"demo/project-alpha · Demo Author · {rng.randrange(1, 9)} files",
                    occurred_at=_clock(day, hour, minute),
                    time_known=True,
                    metadata={
                        "repo": "demo/project-alpha",
                        "sha": f"demo{offset:04d}",
                        "author": "demo-author",
                        "is_oss": False,
                        "is_private": False,
                        "demo": True,
                    },
                    source_ref=f"https://example.invalid/demo/project-alpha/commit/demo{offset:04d}",
                    priority=20,
                )
            )

    return events


def main() -> None:
    init_db()
    conn = get_conn()
    try:
        events = build_events()
        stats = upsert_events(conn, events)
        # Keep daily_metrics consistent with the Garmin demo events so the
        # report's body-data line and the timeline never disagree.
        garmin_days = {
            event.day: event.metadata for event in events if event.source == "garmin"
        }
        today = today_jst()
        for offset in range(30):
            day = today - timedelta(days=offset)
            meta = garmin_days[day.isoformat()]
            upsert_daily_metrics(
                conn,
                day.isoformat(),
                sleep=meta["sleep_hours"],
                steps=meta["steps"],
                resting_hr=meta["resting_hr"],
            )
            # mood/deep work are manual fields: keep them out of the Garmin
            # COALESCE merge so a demo value is clear and self-contained.
            conn.execute(
                "UPDATE daily_metrics SET mood = ?, deepwork = ? WHERE date = ?",
                ((offset % 5) + 1, round(1.5 + (offset % 4) * 0.75, 2), day.isoformat()),
            )
        conn.commit()
    finally:
        conn.close()

    print(
        f"demo data ready: inserted={stats.inserted} updated={stats.updated} "
        f"unchanged={stats.unchanged} skipped={stats.skipped}"
    )
    print("start the UI with: uvicorn app.api:app --reload --port 8000")


if __name__ == "__main__":
    main()
