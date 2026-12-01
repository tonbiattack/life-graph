from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.db import get_conn, init_db
from app.repository import Event, upsert_events


def _seed(db_path) -> None:
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_events(
        conn,
        [
            Event(
                source="garmin",
                external_id="daily:2026-11-30",
                event_type="garmin_daily",
                day="2026-11-30",
                title="睡眠 7:12・歩数 8,412",
                summary="距離 6.30 km・睡眠スコア 78",
                priority=30,
            ),
            Event(
                source="ai_context",
                external_id="ai:dsh/2026-11-30.md",
                event_type="conversation_summary",
                day="2026-11-30",
                title="2026-11-30 LifeGraph の設計",
                summary="3ソースを統合する。",
                source_ref="conversations/dsh/2026-11-30.md",
            ),
            Event(
                source="github",
                external_id="commit:abc123",
                event_type="commit",
                day="2026-11-29",
                title="feat: add timeline",
                summary="alice/life-graph · abc123",
                occurred_at="2026-11-29T10:00:00+09:00",
                time_known=True,
            ),
        ],
    )
    conn.close()


@pytest.fixture
def client(monkeypatch, tmp_path):
    db_path = tmp_path / "api.db"
    monkeypatch.setenv("LIFEGRAPH_DB", str(db_path))
    monkeypatch.setenv("LIFEGRAPH_AI_CONTEXT_DIR", str(tmp_path / "AI-Context"))
    monkeypatch.setenv("LIFEGRAPH_GARMIN_DRIVE_DIR", str(tmp_path / "Garmin"))
    monkeypatch.setenv("LIFEGRAPH_DEFAULT_SINCE_DAYS", "30")
    _seed(db_path)
    with TestClient(app) as test_client:
        yield test_client


def test_health_and_config_hide_secrets(client, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    assert client.get("/api/health").json()["status"] == "ok"

    config = client.get("/api/config").json()
    assert config["githubTokenConfigured"] is True
    assert "secret-token" not in str(config)
    assert {source["id"] for source in config["sources"]} == {"garmin", "ai_context", "github"}
    assert any(item["id"] == "commit" for item in config["eventTypes"])


def test_events_default_range_and_order(client):
    payload = client.get("/api/events").json()
    assert payload["total"] == 3
    assert [item["source"] for item in payload["items"]] == ["garmin", "ai_context", "github"]
    assert payload["items"][0]["time_known"] is False


def test_events_filter_by_source_and_search(client):
    payload = client.get("/api/events", params={"source": ["github"]}).json()
    assert payload["total"] == 1
    assert payload["items"][0]["event_type"] == "commit"

    payload = client.get("/api/events", params={"q": "睡眠"}).json()
    assert payload["total"] == 1
    assert payload["items"][0]["source"] == "garmin"


def test_events_invalid_range_returns_400(client):
    assert client.get("/api/events", params={"start": "2026-13-01"}).status_code == 400
    assert client.get("/api/events", params={"start": "2026-12-01", "end": "2026-11-01"}).status_code == 400


def test_event_detail_and_404(client):
    event_id = client.get("/api/events").json()["items"][0]["id"]
    detail = client.get(f"/api/events/{event_id}").json()
    assert detail["id"] == event_id
    assert detail["sourceLabel"] == "Garmin"
    assert detail["typeLabel"] == "日次サマリー"
    assert client.get("/api/events/99999").status_code == 404


def test_calendar_fills_empty_days(client):
    payload = client.get(
        "/api/calendar", params={"start": "2026-11-29", "end": "2026-12-01"}
    ).json()
    assert [day["day"] for day in payload["days"]] == ["2026-11-29", "2026-11-30", "2026-12-01"]
    assert [day["count"] for day in payload["days"]] == [1, 2, 0]
    assert payload["days"][1]["by_source"] == {"garmin": 1, "ai_context": 1}


def test_summary_and_metrics(client):
    payload = client.get("/api/summary", params={"start": "2026-11-29", "end": "2026-11-30"}).json()
    assert payload["total_events"] == 3
    assert payload["active_days"] == 2
    assert payload["by_source"] == {"garmin": 1, "ai_context": 1, "github": 1}

    metrics = client.get("/api/metrics").json()
    assert set(metrics) >= {"start", "end", "items"}


def test_aggregates_week_and_month(client):
    weeks = client.get(
        "/api/aggregates",
        params={"start": "2026-11-01", "end": "2026-12-05", "granularity": "week"},
    ).json()
    buckets = {bucket["bucket"]: bucket for bucket in weeks["buckets"]}
    assert buckets["2026-W48"]["count"] == 1
    assert buckets["2026-W49"]["count"] == 2
    assert buckets["2026-W49"]["by_source"] == {"garmin": 1, "ai_context": 1}

    months = client.get(
        "/api/aggregates",
        params={"start": "2026-11-01", "end": "2026-12-05", "granularity": "month"},
    ).json()
    assert [bucket["bucket"] for bucket in months["buckets"]] == ["2026-11"]
    assert client.get("/api/aggregates", params={"granularity": "day"}).status_code == 400


def test_report_endpoints(client):
    daily = client.get("/api/report", params={"date": "2026-11-30"}).json()
    assert daily["kind"] == "daily"
    assert daily["period"] == "2026-11-30"
    assert "# 日報 2026-11-30 (月)" in daily["markdown"]
    assert "AI会話" in daily["markdown"]

    monthly = client.get("/api/report", params={"month": "2026-11"}).json()
    assert monthly["kind"] == "monthly"
    assert "## 週別集計" in monthly["markdown"]

    assert client.get("/api/report").status_code == 400
    assert client.get("/api/report", params={"date": "2026-11-30", "month": "2026-11"}).status_code == 400
    assert client.get("/api/report", params={"month": "2026-13"}).status_code == 400


def test_sync_status_lists_sources_and_runs(client):
    payload = client.get("/api/sync/status").json()
    assert payload["sources"] == []
    assert payload["runs"] == []


def test_sync_endpoint_rejects_unknown_source(client):
    response = client.post("/api/sync", json={"sources": ["nope"]})
    assert response.status_code == 400
    assert "未対応" in response.json()["detail"]


def test_sync_endpoint_returns_report(client, monkeypatch):
    def fake_run_sync(**kwargs):
        return {
            "status": "ok",
            "since": kwargs.get("since"),
            "until": kwargs.get("until"),
            "sources": [
                {
                    "source": "garmin",
                    "status": "ok",
                    "written": 2,
                    "seen": 2,
                    "unchanged": 0,
                    "skipped": 0,
                    "error": None,
                    "warnings": [],
                }
            ],
        }

    monkeypatch.setattr("sync.runner.run_sync", fake_run_sync)
    payload = client.post(
        "/api/sync", json={"sources": ["garmin"], "since": "2026-11-01", "until": "2026-11-30"}
    ).json()
    assert payload["status"] == "ok"
    assert payload["sources"][0]["written"] == 2


def test_static_ui_is_served(client):
    index = client.get("/")
    assert index.status_code == 200
    assert "text/html" in index.headers["content-type"]
    assert "LifeGraph" in index.text
    assert client.get("/static/app.js").status_code == 200
