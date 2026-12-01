"""FastAPI application: timeline, search, calendar, summary and sync API."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import (
    EVENT_TYPE_LABELS,
    KNOWN_SOURCES,
    SOURCE_LABELS,
    load_config,
    load_env_file,
)
from .db import get_conn, init_db
from .repository import (
    aggregate_events,
    daily_counts,
    get_event,
    query_events,
    recent_sync_runs,
    source_states,
    summary,
)
from .report import build_daily_report, build_monthly_report, month_bounds
from .timeutil import normalize_day, today_jst

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "web" / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_env_file()
    init_db()
    yield


app = FastAPI(title="LifeGraph", version="0.1.0", lifespan=lifespan)


def get_db():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


class SyncRequest(BaseModel):
    sources: list[str] | None = None
    since: str | None = None
    until: str | None = None


def _range(start: str | None, end: str | None, default_days: int) -> tuple[str, str]:
    today = today_jst()
    end_day = normalize_day(end) if end else today.isoformat()
    if end_day is None:
        raise HTTPException(status_code=400, detail="end は YYYY-MM-DD で指定してください")
    start_day = normalize_day(start) if start else None
    if start and start_day is None:
        raise HTTPException(status_code=400, detail="start は YYYY-MM-DD で指定してください")
    if start_day is None:
        start_day = (date.fromisoformat(end_day) - timedelta(days=default_days)).isoformat()
    if start_day > end_day:
        raise HTTPException(status_code=400, detail="start は end 以前にしてください")
    return start_day, end_day


def _source_list(source: list[str] | None) -> list[str]:
    if not source:
        return []
    result: list[str] = []
    for value in source:
        result.extend(part.strip() for part in value.split(",") if part.strip())
    return result


@app.get("/", include_in_schema=False)
def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():  # pragma: no cover - defensive
        return RedirectResponse(url="/docs")
    return FileResponse(index_file)


@app.get("/api/health")
def health():
    return {"status": "ok", "db": str(load_config().db_path)}


@app.get("/api/config")
def get_config():
    config = load_config()
    return {
        **config.public_dict(),
        "sources": [{"id": source, "label": SOURCE_LABELS.get(source, source)} for source in KNOWN_SOURCES],
        "eventTypes": [{"id": key, "label": value} for key, value in EVENT_TYPE_LABELS.items()],
    }


@app.get("/api/events")
def list_events(
    start: str | None = None,
    end: str | None = None,
    source: list[str] | None = Query(default=None),
    event_type: list[str] | None = Query(default=None, alias="type"),
    q: str | None = None,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    conn=Depends(get_db),
):
    config = load_config()
    start_day, end_day = _range(start, end, config.default_since_days)
    items, total = query_events(
        conn,
        start=start_day,
        end=end_day,
        sources=_source_list(source),
        types=_source_list(event_type),
        q=q,
        limit=limit,
        offset=offset,
    )
    return {
        "start": start_day,
        "end": end_day,
        "limit": limit,
        "offset": offset,
        "total": total,
        "items": items,
    }


@app.get("/api/events/{event_id}")
def event_detail(event_id: int, conn=Depends(get_db)):
    event = get_event(conn, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="イベントが見つかりません")
    event["sourceLabel"] = SOURCE_LABELS.get(event["source"], event["source"])
    event["typeLabel"] = EVENT_TYPE_LABELS.get(event["event_type"], event["event_type"])
    return event


@app.get("/api/calendar")
def calendar(
    start: str | None = None,
    end: str | None = None,
    source: list[str] | None = Query(default=None),
    conn=Depends(get_db),
):
    start_day, end_day = _range(start, end, 120)
    span = (date.fromisoformat(end_day) - date.fromisoformat(start_day)).days + 1
    if span > 400:
        raise HTTPException(status_code=400, detail="期間は400日以内にしてください")
    counts = {
        entry["day"]: entry
        for entry in daily_counts(conn, start_day, end_day, _source_list(source))
    }
    days = []
    cursor = date.fromisoformat(start_day)
    while cursor <= date.fromisoformat(end_day):
        key = cursor.isoformat()
        entry = counts.get(key)
        days.append(
            {
                "day": key,
                "count": entry["count"] if entry else 0,
                "by_source": entry["by_source"] if entry else {},
            }
        )
        cursor += timedelta(days=1)
    return {"start": start_day, "end": end_day, "days": days}


@app.get("/api/summary")
def get_summary(
    start: str | None = None,
    end: str | None = None,
    source: list[str] | None = Query(default=None),
    conn=Depends(get_db),
):
    config = load_config()
    start_day, end_day = _range(start, end, config.default_since_days)
    data = summary(conn, start_day, end_day, _source_list(source))
    data["sourceLabels"] = SOURCE_LABELS
    data["typeLabels"] = EVENT_TYPE_LABELS
    return data


@app.get("/api/metrics")
def metrics(
    start: str | None = None,
    end: str | None = None,
    conn=Depends(get_db),
):
    start_day, end_day = _range(start, end, 90)
    rows = conn.execute(
        """
        SELECT date, sleep, steps, resting_hr, mood, deepwork
        FROM daily_metrics
        WHERE date BETWEEN ? AND ?
        ORDER BY date
        """,
        (start_day, end_day),
    ).fetchall()
    return {"start": start_day, "end": end_day, "items": [dict(row) for row in rows]}


@app.get("/api/aggregates")
def get_aggregates(
    start: str | None = None,
    end: str | None = None,
    granularity: str = "week",
    source: list[str] | None = Query(default=None),
    conn=Depends(get_db),
):
    if granularity not in {"week", "month"}:
        raise HTTPException(status_code=400, detail="granularity は week か month を指定してください")
    config = load_config()
    start_day, end_day = _range(start, end, config.default_since_days)
    buckets = aggregate_events(
        conn, start_day, end_day, _source_list(source), granularity=granularity
    )
    return {
        "granularity": granularity,
        "start": start_day,
        "end": end_day,
        "buckets": buckets,
    }


@app.get("/api/report")
def get_report(
    date: str | None = None,
    month: str | None = None,
    source: list[str] | None = Query(default=None),
    conn=Depends(get_db),
):
    if bool(date) == bool(month):
        raise HTTPException(status_code=400, detail="date か month のどちらか一方を指定してください")
    sources = _source_list(source)
    try:
        if date:
            markdown = build_daily_report(conn, date, sources)
            return {"kind": "daily", "period": date, "markdown": markdown}
        month_bounds(month)
        markdown = build_monthly_report(conn, month, sources)
        return {"kind": "monthly", "period": month, "markdown": markdown}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/sync/status")
def sync_status(conn=Depends(get_db)):
    return {
        "sources": source_states(conn),
        "runs": recent_sync_runs(conn, limit=20),
    }


@app.post("/api/sync")
def run_sync_endpoint(payload: SyncRequest | None = None):
    from sync.runner import run_sync

    request = payload or SyncRequest()
    sources = [s for s in (request.sources or []) if s]
    try:
        return run_sync(sources=sources or None, since=request.since, until=request.until)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
