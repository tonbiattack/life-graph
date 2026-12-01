"""Markdown reports generated locally from stored events.

The reports are deliberately plain Markdown: they can be copied into a note,
committed to a private vault, or fed to an AI later, but no data leaves the
machine when they are generated.
"""

from __future__ import annotations

import calendar
from collections import Counter
from datetime import date
from typing import Iterable

from .config import SOURCE_LABELS
from .repository import aggregate_events, daily_counts, garmin_metric_summary, query_events
from .timeutil import normalize_day

WEEKDAYS = "月火水木金土日"


def month_bounds(month: str) -> tuple[str, str]:
    """Return the first and last day of ``YYYY-MM``."""
    try:
        year_text, month_text = month.split("-", 1)
        year = int(year_text)
        month_number = int(month_text)
        if len(year_text) != 4 or len(month_text) != 2:
            raise ValueError
        last = calendar.monthrange(year, month_number)[1]
    except (ValueError, TypeError):
        raise ValueError("month は YYYY-MM 形式で指定してください") from None
    return f"{year:04d}-{month_number:02d}-01", f"{year:04d}-{month_number:02d}-{last:02d}"


def _weekday(day: str) -> str:
    return WEEKDAYS[date.fromisoformat(day).weekday()]


def _source_label(source: str) -> str:
    return SOURCE_LABELS.get(source, source)


def _source_counts(items: Iterable[dict]) -> Counter:
    return Counter(item["source"] for item in items)


def _metric_line(conn, day: str) -> str | None:
    row = conn.execute(
        "SELECT sleep, steps, resting_hr FROM daily_metrics WHERE date = ?", (day,)
    ).fetchone()
    if row is None:
        return None
    parts = []
    if row["sleep"] is not None:
        hours = float(row["sleep"])
        parts.append(f"睡眠 {int(hours)}時間{round((hours % 1) * 60):02d}分")
    if row["steps"] is not None:
        parts.append(f"歩数 {int(row['steps']):,}")
    if row["resting_hr"] is not None:
        parts.append(f"安静時心拍 {int(row['resting_hr'])} bpm")
    return " / ".join(parts) if parts else None


def _garmin_line(metrics: dict) -> str | None:
    parts = []
    if metrics.get("avg_sleep_hours") is not None:
        hours = float(metrics["avg_sleep_hours"])
        parts.append(f"平均睡眠 {int(hours)}時間{round((hours % 1) * 60):02d}分")
    if metrics.get("avg_steps") is not None:
        parts.append(f"平均歩数 {round(metrics['avg_steps']):,}")
    if metrics.get("avg_resting_hr") is not None:
        parts.append(f"平均安静時心拍 {metrics['avg_resting_hr']} bpm")
    return " / ".join(parts) if parts else None


def _time_label(event: dict) -> str:
    if not event.get("time_known") or not event.get("occurred_at"):
        return "終日"
    value = event["occurred_at"]
    return value[11:16] if len(value) >= 16 else "終日"


def _event_bullet(event: dict) -> str:
    label = _source_label(event["source"])
    line = f"- {_time_label(event)} [{label}] {event['title']}"
    summary = (event.get("summary") or "").strip()
    if summary:
        line += f" — {summary.splitlines()[0][:160]}"
    return line


def build_daily_report(conn, day: str, sources: Iterable[str] | None = None) -> str:
    """Render one day as Markdown."""
    day = normalize_day(day)
    if day is None:
        raise ValueError("date は YYYY-MM-DD 形式で指定してください")
    sources = list(sources or [])
    events, total = query_events(conn, day, day, sources, limit=1000)
    counts = _source_counts(events)

    lines = [f"# 日報 {day} ({_weekday(day)})", ""]
    lines.append(f"- イベント数: {total}")
    if counts:
        summary = " / ".join(f"{_source_label(source)} {count}" for source, count in counts.most_common())
        lines.append(f"- ソース別: {summary}")

    metric = _metric_line(conn, day) if (not sources or "garmin" in sources) else None
    if metric:
        lines.append(f"- 身体データ: {metric}")
    elif not sources or "garmin" in sources:
        lines.append("- 身体データ: 記録なし（欠損とゼロは区別しています）")

    lines.extend(["", "## タイムライン", ""])
    if not events:
        lines.append("- 記録なし")
    else:
        for event in events:
            lines.append(_event_bullet(event))

    lines.extend(["", "---", "LifeGraph がローカルデータから生成（AI送信なし）"])
    return "\n".join(lines)


def build_monthly_report(conn, month: str, sources: Iterable[str] | None = None) -> str:
    """Render one calendar month as Markdown with weekly aggregates."""
    start, end = month_bounds(month)
    sources = list(sources or [])
    events, total = query_events(conn, start, end, sources, limit=100)
    # ``query_events`` caps the rows but returns the true total.
    days = daily_counts(conn, start, end, sources)
    active_days = len(days)
    counts = _source_counts(events) if total <= 100 else Counter()
    if total > 100:
        rows = conn.execute(
            "SELECT source, COUNT(*) AS n FROM events WHERE day BETWEEN ? AND ?"
            + (" AND source IN (" + ",".join("?" for _ in sources) + ")" if sources else "")
            + " GROUP BY source",
            [start, end, *sources],
        ).fetchall()
        counts = Counter({row["source"]: int(row["n"]) for row in rows})

    lines = [f"# 月報 {start[:7]}", ""]
    lines.append(f"- 期間: {start} 〜 {end}")
    lines.append(f"- イベント数: {total}")
    lines.append(f"- 記録日数: {active_days} 日")
    if counts:
        summary = " / ".join(f"{_source_label(source)} {count}" for source, count in counts.most_common())
        lines.append(f"- ソース別: {summary}")

    metrics = garmin_metric_summary(conn, start, end) if (not sources or "garmin" in sources) else {}
    garmin = _garmin_line(metrics)
    if garmin:
        lines.append(f"- 身体データ: {garmin}")

    lines.extend(["", "## 週別集計", "", "| 週 | イベント | 内訳 |", "| --- | ---: | --- |"])
    buckets = aggregate_events(conn, start, end, sources, "week")
    if not buckets:
        lines.append("| — | 0 | — |")
    else:
        for bucket in buckets:
            detail = " / ".join(
                f"{_source_label(source)} {count}" for source, count in sorted(bucket["by_source"].items())
            )
            lines.append(f"| {bucket['bucket']} | {bucket['count']} | {detail} |")

    lines.extend(["", "## 日別イベント数", "", "| 日 | イベント |", "| --- | ---: |"])
    if not days:
        lines.append("| — | 0 |")
    else:
        for entry in days:
            lines.append(f"| {entry['day']} | {entry['count']} |")

    lines.extend(["", "## 主なイベント", ""])
    if not events:
        lines.append("- 記録なし")
    else:
        current_day = None
        for event in events:
            if event["day"] != current_day:
                if current_day is not None:
                    lines.append("")
                current_day = event["day"]
                lines.append(f"### {current_day} ({_weekday(current_day)})")
                lines.append("")
            lines.append(_event_bullet(event))
        if total > len(events):
            lines.extend(["", f"- ほか {total - len(events)} 件（期間を絞るか日報を利用してください）"])

    lines.extend(["", "---", "LifeGraph がローカルデータから生成（AI送信なし）"])
    return "\n".join(lines)
