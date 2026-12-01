"""Sync orchestration: per-source runs, isolation, state and retries.

Each source runs in its own transaction and its own ``sync_runs`` row.  A
failure (network, authentication, malformed export) is recorded and reported,
but never prevents the remaining sources from syncing.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import dataclass
from typing import Callable

from app.config import KNOWN_SOURCES, SOURCE_LABELS, Config, load_config, load_env_file
from app.db import get_conn, init_db
from app.repository import (
    finish_sync_run,
    record_source_state,
    resolve_since,
    start_sync_run,
)
from app.timeutil import normalize_day, now_jst, today_jst

from . import ai_context, garmin_drive, github
from .base import SyncResult

logger = logging.getLogger(__name__)

Adapter = Callable[[object, Config, str, str], SyncResult]

ADAPTERS: dict[str, Adapter] = {
    "garmin": garmin_drive.sync,
    "ai_context": ai_context.sync,
    "github": github.sync,
}


@dataclass
class SourceReport:
    source: str
    label: str
    status: str
    seen: int
    written: int
    unchanged: int
    skipped: int
    since: str | None
    until: str | None
    error: str | None
    warnings: list[str]
    duration_ms: int

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "label": self.label,
            "status": self.status,
            "seen": self.seen,
            "written": self.written,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
            "since": self.since,
            "until": self.until,
            "error": self.error,
            "warnings": self.warnings,
            "durationMs": self.duration_ms,
        }


def _overall_status(statuses: list[str]) -> str:
    relevant = [status for status in statuses if status != "skipped"]
    if not relevant:
        return "skipped"
    if all(status == "ok" for status in relevant):
        return "ok"
    if all(status == "failed" for status in relevant):
        return "failed"
    return "partial"


def run_sync(
    *,
    sources: list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    config: Config | None = None,
    db_path: str | None = None,
) -> dict:
    cfg = config or load_config()
    explicit_since = normalize_day(since) if since else None
    if since and explicit_since is None:
        raise ValueError("since は YYYY-MM-DD 形式で指定してください")
    until_day = normalize_day(until) if until else today_jst().isoformat()
    if until and until_day is None:
        raise ValueError("until は YYYY-MM-DD 形式で指定してください")
    if explicit_since and until_day and explicit_since > until_day:
        raise ValueError("since は until 以前にしてください")

    init_db(db_path)
    conn = get_conn(db_path)

    requested = sources or list(ADAPTERS)
    unknown = [source for source in requested if source not in ADAPTERS]
    if unknown:
        conn.close()
        raise ValueError(f"未対応のソースです: {', '.join(unknown)}")

    reports: list[SourceReport] = []
    for source in requested:
        adapter = ADAPTERS[source]
        since_day = resolve_since(conn, source, explicit_since, cfg.default_since_days)
        run_id = start_sync_run(conn, source, explicit_since)
        started = time.monotonic()
        try:
            result = adapter(conn, cfg, since_day, until_day)
        except Exception as exc:  # noqa: BLE001 - isolate one source completely
            conn.rollback()
            logger.exception("sync failed: %s", source)
            result = SyncResult(
                source=source,
                status="failed",
                since=since_day,
                until=until_day,
                error=f"{type(exc).__name__}: {exc}",
            )
        duration_ms = int((time.monotonic() - started) * 1000)

        success = result.status == "ok"
        record_source_state(
            conn,
            source,
            result.status,
            cursor=until_day if success else None,
            error=result.error,
            success=success,
        )
        finish_sync_run(
            conn,
            run_id,
            result.status,
            seen=result.seen,
            written=result.written,
            skipped=result.skipped,
            error=result.error,
        )
        conn.commit()
        reports.append(
            SourceReport(
                source=source,
                label=SOURCE_LABELS.get(source, source),
                status=result.status,
                seen=result.seen,
                written=result.written,
                unchanged=result.unchanged,
                skipped=result.skipped,
                since=result.since or since_day,
                until=result.until or until_day,
                error=result.error,
                warnings=result.warnings,
                duration_ms=duration_ms,
            )
        )

    overall = _overall_status([report.status for report in reports])
    payload = {
        "status": overall,
        "since": explicit_since or reports[0].since if reports else None,
        "until": until_day,
        "syncedAt": now_jst().replace(microsecond=0).isoformat(),
        "sources": [report.to_dict() for report in reports],
    }
    conn.close()
    return payload


def _use_utf8_console() -> None:
    """Avoid ``UnicodeEncodeError`` on Windows consoles using cp932.

    Metadata often contains characters such as ``·`` that the default console
    code page cannot encode; falling back to UTF-8 with replacement keeps the
    CLI report readable instead of crashing after a successful sync.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):  # pragma: no cover - exotic streams
            pass


def main(argv: list[str] | None = None) -> int:
    _use_utf8_console()
    load_env_file()
    parser = argparse.ArgumentParser(description="LifeGraph の同期を実行します")
    parser.add_argument(
        "--sources",
        nargs="+",
        default=list(ADAPTERS),
        help=f"スペースまたはカンマ区切り ({', '.join(ADAPTERS)})",
    )
    parser.add_argument("--since", help="開始日 YYYY-MM-DD（既定: 前回成功位置または30日前）")
    parser.add_argument("--until", help="終了日 YYYY-MM-DD（既定: 今日）")
    parser.add_argument("--db", help="SQLite ファイルパス")
    parser.add_argument("--json", action="store_true", help="JSON で出力")
    args = parser.parse_args(argv)

    sources = []
    for chunk in args.sources:
        sources.extend(part.strip() for part in chunk.split(",") if part.strip())
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        report = run_sync(sources=sources, since=args.since, until=args.until, db_path=args.db)
    except ValueError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"同期結果: {report['status']} ({report['since']} 〜 {report['until']})")
        for source in report["sources"]:
            print(
                f"  {source['label']}: {source['status']} "
                f"取得 {source['seen']} / 更新 {source['written']} / 変更なし {source['unchanged']}"
            )
            if source["error"]:
                print(f"    エラー: {source['error']}")
            for warning in source["warnings"][:5]:
                print(f"    警告: {warning}")
    return 0 if report["status"] in {"ok", "partial", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
