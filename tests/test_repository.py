from __future__ import annotations

from app.repository import (
    Event,
    aggregate_events,
    daily_counts,
    get_event,
    query_events,
    summary,
    upsert_daily_metrics,
    upsert_events,
)


def test_upsert_is_idempotent(conn, make_event):
    event = make_event()
    first = upsert_events(conn, [event])
    second = upsert_events(conn, [make_event()])
    assert first.inserted == 1
    assert first.written == 1
    assert second.unchanged == 1
    assert second.written == 0


def test_equal_priority_update_reflects_edit(conn, make_event):
    upsert_events(conn, [make_event(summary="v1", priority=20)])
    stats = upsert_events(conn, [make_event(summary="v2", priority=20)])
    assert stats.updated == 1
    items, _ = query_events(conn)
    assert items[0]["summary"] == "v2"


def test_higher_priority_is_not_overwritten_by_legacy_route(conn, make_event):
    upsert_events(conn, [make_event(summary="rich", priority=30)])
    stats = upsert_events(conn, [make_event(summary="thin", priority=10)])
    assert stats.skipped == 1
    items, _ = query_events(conn)
    assert items[0]["summary"] == "rich"


def test_events_without_day_or_title_are_skipped(conn, make_event):
    stats = upsert_events(conn, [make_event(day=""), make_event(external_id="x", title="")])
    assert stats.skipped == 2


def test_query_orders_by_day_then_occurred_at_with_unknown_last(conn):
    events = [
        Event("garmin", "a", "garmin_daily", "2026-11-30", "終日", priority=30),
        Event(
            "github",
            "b",
            "commit",
            "2026-11-30",
            "朝",
            occurred_at="2026-11-30T09:00:00+09:00",
            time_known=True,
            priority=20,
        ),
        Event(
            "github",
            "c",
            "commit",
            "2026-11-30",
            "昼",
            occurred_at="2026-11-30T12:00:00+09:00",
            time_known=True,
            priority=20,
        ),
    ]
    upsert_events(conn, events)
    items, total = query_events(conn)
    assert total == 3
    assert [item["title"] for item in items] == ["昼", "朝", "終日"]


def test_query_filters_source_type_and_search(conn, make_event):
    upsert_events(
        conn,
        [
            make_event(external_id="1", source="garmin", title="睡眠 7:12", summary="歩数 8412"),
            make_event(external_id="2", source="github", title="Merge pull request #12", summary="repo"),
        ],
    )
    items, _ = query_events(conn, sources=["garmin"])
    assert [item["source"] for item in items] == ["garmin"]

    items, _ = query_events(conn, types=["note"])
    assert len(items) == 2

    items, _ = query_events(conn, q="pull request")
    assert len(items) == 1
    assert items[0]["external_id"] == "2"


def test_search_treats_percent_as_literal(conn, make_event):
    upsert_events(conn, [make_event(title="100% 完了"), make_event(external_id="2", title="1000 完了")])
    items, _ = query_events(conn, q="100%")
    assert len(items) == 1
    assert items[0]["title"] == "100% 完了"


def test_daily_counts_and_summary(conn, make_event):
    upsert_events(
        conn,
        [
            make_event(external_id="1", source="garmin", day="2026-11-30"),
            make_event(external_id="2", source="github", day="2026-11-30"),
            make_event(external_id="3", source="github", day="2026-11-29"),
        ],
    )
    counts = daily_counts(conn)
    assert counts[0]["day"] == "2026-11-29"
    by_day = {item["day"]: item for item in counts}
    assert by_day["2026-11-30"]["count"] == 2
    assert by_day["2026-11-30"]["by_source"] == {"garmin": 1, "github": 1}

    data = summary(conn)
    assert data["total_events"] == 3
    assert data["active_days"] == 2
    assert data["by_source"] == {"garmin": 1, "github": 2}


def test_garmin_metrics_merge_preserves_manual_fields(conn):
    conn.execute(
        "INSERT INTO daily_metrics(date, mood, deepwork) VALUES ('2026-11-30', 4, 2.5)"
    )
    conn.commit()
    upsert_daily_metrics(conn, "2026-11-30", sleep=7.2, steps=8412, resting_hr=52)
    row = conn.execute("SELECT * FROM daily_metrics WHERE date = '2026-11-30'").fetchone()
    assert row["sleep"] == 7.2
    assert row["steps"] == 8412
    assert row["resting_hr"] == 52
    assert row["mood"] == 4
    assert row["deepwork"] == 2.5

    upsert_daily_metrics(conn, "2026-11-30", steps=9000)
    row = conn.execute("SELECT * FROM daily_metrics WHERE date = '2026-11-30'").fetchone()
    assert row["sleep"] == 7.2
    assert row["steps"] == 9000


def test_get_event_returns_metadata_dict(conn, make_event):
    upsert_events(conn, [make_event(metadata={"k": "v"})])
    items, _ = query_events(conn)
    event = get_event(conn, items[0]["id"])
    assert event is not None
    assert event["metadata"] == {"k": "v"}
    assert get_event(conn, 999) is None


def test_summary_hides_garmin_metrics_for_other_source_filter(conn, make_event):
    upsert_events(conn, [make_event(source="github")])
    data = summary(conn, sources=["github"])
    assert data["garmin_metrics"]["avg_steps"] is None


def test_aggregate_events_groups_iso_weeks_and_months(conn, make_event):
    upsert_events(
        conn,
        [
            make_event(external_id="sun", source="github", day="2026-11-29"),
            make_event(external_id="mon", source="garmin", day="2026-11-30"),
            make_event(external_id="dec", source="github", day="2026-12-01"),
        ],
    )
    weeks = aggregate_events(conn, "2026-11-01", "2026-12-05", granularity="week")
    by_week = {bucket["bucket"]: bucket for bucket in weeks}
    assert by_week["2026-W48"]["count"] == 1
    assert by_week["2026-W48"]["start"] == "2026-11-23"
    assert by_week["2026-W49"]["count"] == 2
    assert by_week["2026-W49"]["by_source"] == {"garmin": 1, "github": 1}

    months = aggregate_events(conn, "2026-11-01", "2026-12-31", granularity="month")
    assert [bucket["bucket"] for bucket in months] == ["2026-11", "2026-12"]
    assert months[0]["count"] == 2
    assert months[1]["start"] == "2026-12-01"
    assert months[1]["end"] == "2026-12-31"

    filtered = aggregate_events(conn, "2026-11-01", "2026-12-31", ["garmin"], "week")
    assert [bucket["count"] for bucket in filtered] == [1]
    assert filtered[0]["end"] == "2026-12-06"
