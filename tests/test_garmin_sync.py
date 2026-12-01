from __future__ import annotations

from app.db import get_conn, init_db
from app.repository import Event, upsert_daily_metrics, upsert_events
from app.timeutil import today_jst
from sync import garmin_sync


class FakeClient:
    def __init__(self, steps: int = 9000, sleep_seconds: int = 8 * 3600) -> None:
        self.steps = steps
        self.sleep_seconds = sleep_seconds

    def get_steps_data(self, day: str):
        return [{"steps": self.steps}]

    def get_sleep_data(self, day: str):
        return {"dailySleepDTO": {"sleepTimeSeconds": self.sleep_seconds}}


def test_direct_sync_writes_daily_metrics_and_event(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEGRAPH_DB", str(tmp_path / "direct.db"))
    init_db()

    result = garmin_sync.sync(FakeClient())

    assert result["steps"] == 9000
    assert result["sleep_hours"] == 8.0
    conn = get_conn()
    try:
        metric = conn.execute("SELECT * FROM daily_metrics").fetchone()
        assert metric["date"] == result["day"]
        assert metric["steps"] == 9000
        assert metric["sleep"] == 8.0
        event = conn.execute("SELECT * FROM events").fetchone()
        assert event["event_type"] == "garmin_direct"
        assert event["priority"] == 10
    finally:
        conn.close()


def test_direct_sync_defers_to_existing_drive_event(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEGRAPH_DB", str(tmp_path / "direct.db"))
    init_db()
    day = today_jst().isoformat()
    conn = get_conn()
    try:
        upsert_daily_metrics(conn, day, sleep=7.0, steps=8000, resting_hr=50)
        upsert_events(
            conn,
            [
                Event(
                    source="garmin",
                    external_id=f"daily:{day}",
                    event_type="garmin_daily",
                    day=day,
                    title="Drive",
                    priority=30,
                )
            ],
        )
        conn.commit()

        garmin_sync.sync(FakeClient(steps=9000, sleep_seconds=8 * 3600))

        metric = conn.execute("SELECT * FROM daily_metrics WHERE date = ?", (day,)).fetchone()
        assert metric["steps"] == 8000
        assert metric["sleep"] == 7.0
        assert conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] == 1
    finally:
        conn.close()
