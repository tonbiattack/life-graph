from __future__ import annotations

import pytest

from app.report import build_daily_report, build_monthly_report, month_bounds
from app.repository import Event, upsert_daily_metrics, upsert_events


def _seed(conn, make_event):
    upsert_events(
        conn,
        [
            make_event(
                external_id="garmin:2026-11-30",
                source="garmin",
                event_type="garmin_daily",
                day="2026-11-30",
                title="睡眠 7:12・歩数 8,412",
                summary="距離 6.30 km・睡眠スコア 78",
                priority=30,
            ),
            make_event(
                external_id="ai:2026-11-30",
                source="ai_context",
                event_type="conversation_summary",
                day="2026-11-30",
                title="2026-11-30 LifeGraph の設計",
                summary="3ソースを統合する。",
            ),
            make_event(
                external_id="commit:abc",
                source="github",
                event_type="commit",
                day="2026-11-30",
                title="feat: add report API",
                occurred_at="2026-11-30T17:07:00+09:00",
                time_known=True,
            ),
        ],
    )
    upsert_daily_metrics(conn, "2026-11-30", sleep=7.2, steps=8412, resting_hr=52)


def test_month_bounds_and_validation():
    assert month_bounds("2026-11") == ("2026-11-01", "2026-11-30")
    assert month_bounds("2024-02") == ("2024-02-01", "2024-02-29")
    for bad in ("2026-13", "2026-1", "2026", ""):
        with pytest.raises(ValueError):
            month_bounds(bad)


def test_daily_report_contains_metrics_timeline_and_counts(conn, make_event):
    _seed(conn, make_event)
    report = build_daily_report(conn, "2026-11-30")
    assert report.startswith("# 日報 2026-11-30 (月)")
    assert "- イベント数: 3" in report
    assert "Garmin 1" in report
    assert "AI会話 1" in report
    assert "GitHub 1" in report
    assert "睡眠 7時間12分" in report
    assert "歩数 8,412" in report
    assert "17:07 [GitHub] feat: add report API" in report
    assert "終日 [Garmin] 睡眠 7:12・歩数 8,412" in report
    assert "AI送信なし" in report


def test_daily_report_marks_missing_data_and_empty_days(conn, make_event):
    _seed(conn, make_event)
    empty = build_daily_report(conn, "2026-11-01")
    assert "- イベント数: 0" in empty
    assert "- 記録なし" in empty
    assert "欠損とゼロは区別" in empty

    filtered = build_daily_report(conn, "2026-11-30", ["ai_context"])
    assert "GitHub" not in filtered
    assert "身体データ" not in filtered


def test_daily_report_rejects_bad_date(conn):
    with pytest.raises(ValueError):
        build_daily_report(conn, "2026-11-31")


def test_monthly_report_has_weekly_table_and_day_list(conn, make_event):
    _seed(conn, make_event)
    report = build_monthly_report(conn, "2026-11")
    assert report.startswith("# 月報 2026-11")
    assert "- イベント数: 3" in report
    assert "- 記録日数: 1 日" in report
    assert "## 週別集計" in report
    assert "| 2026-W49 | 3 |" in report
    assert "## 日別イベント数" in report
    assert "| 2026-11-30 | 3 |" in report
    assert "### 2026-11-30 (月)" in report
    assert "平均睡眠 7時間12分" in report
