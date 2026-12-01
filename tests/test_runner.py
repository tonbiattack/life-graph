from __future__ import annotations

import pytest

from sync import runner
from sync.base import SyncResult


def _result(source: str, status: str = "ok", **kwargs) -> SyncResult:
    values = dict(source=source, status=status, seen=2, written=1, unchanged=1)
    values.update(kwargs)
    return SyncResult(**values)


def test_run_sync_records_state_and_isolates_failures(conn, tmp_path, make_config, monkeypatch):
    calls = []

    def ok(conn, cfg, since, until):
        calls.append(("ok", since, until))
        return _result("ok", since=since, until=until)

    def bad(conn, cfg, since, until):
        calls.append(("bad", since, until))
        raise RuntimeError("boom")

    monkeypatch.setitem(runner.ADAPTERS, "ok", ok)
    monkeypatch.setitem(runner.ADAPTERS, "bad", bad)

    report = runner.run_sync(
        sources=["ok", "bad"],
        since="2026-11-01",
        until="2026-11-30",
        config=make_config(),
        db_path=tmp_path / "runner.db",
    )

    assert report["status"] == "partial"
    assert [item["status"] for item in report["sources"]] == ["ok", "failed"]
    assert "boom" in report["sources"][1]["error"]
    assert calls == [("ok", "2026-11-01", "2026-11-30"), ("bad", "2026-11-01", "2026-11-30")]

    from app.db import get_conn

    check = get_conn(tmp_path / "runner.db")
    states = {row["source"]: row for row in check.execute("SELECT * FROM source_state").fetchall()}
    assert states["ok"]["status"] == "ok"
    assert states["ok"]["cursor"] == "2026-11-30"
    assert states["ok"]["last_success_at"] is not None
    assert states["bad"]["status"] == "failed"
    assert states["bad"]["cursor"] is None
    assert states["bad"]["last_success_at"] is None

    runs = check.execute("SELECT source, status FROM sync_runs ORDER BY id").fetchall()
    assert [(row["source"], row["status"]) for row in runs] == [("ok", "ok"), ("bad", "failed")]
    check.close()


def test_success_advances_cursor_but_partial_does_not(tmp_path, make_config, monkeypatch):
    def partial(conn, cfg, since, until):
        return _result("partial", status="partial", error="one repo failed", since=since, until=until)

    monkeypatch.setitem(runner.ADAPTERS, "partial", partial)
    report = runner.run_sync(
        sources=["partial"],
        since="2026-11-01",
        until="2026-11-30",
        config=make_config(),
        db_path=tmp_path / "partial.db",
    )
    assert report["status"] == "partial"
    from app.db import get_conn

    check = get_conn(tmp_path / "partial.db")
    state = check.execute("SELECT * FROM source_state WHERE source = 'partial'").fetchone()
    assert state["status"] == "partial"
    assert state["cursor"] is None
    check.close()


def test_unknown_source_is_rejected(tmp_path, make_config):
    with pytest.raises(ValueError, match="未対応"):
        runner.run_sync(sources=["nope"], config=make_config(), db_path=tmp_path / "x.db")


def test_invalid_dates_are_rejected(tmp_path, make_config):
    with pytest.raises(ValueError, match="since"):
        runner.run_sync(since="not-a-date", config=make_config(), db_path=tmp_path / "x.db")
    with pytest.raises(ValueError, match="until"):
        runner.run_sync(until="2026-13-01", config=make_config(), db_path=tmp_path / "x.db")
    with pytest.raises(ValueError, match="以前"):
        runner.run_sync(
            since="2026-11-30",
            until="2026-11-01",
            config=make_config(),
            db_path=tmp_path / "x.db",
        )


def test_all_failed_status(tmp_path, make_config, monkeypatch):
    def bad(conn, cfg, since, until):
        return _result("bad", status="failed", error="down")

    monkeypatch.setitem(runner.ADAPTERS, "bad", bad)
    report = runner.run_sync(
        sources=["bad"], config=make_config(), db_path=tmp_path / "failed.db"
    )
    assert report["status"] == "failed"


def test_cli_accepts_space_and_comma_separated_sources(tmp_path, monkeypatch, capsys):
    calls = {}

    def fake_run_sync(**kwargs):
        calls.update(kwargs)
        return {"status": "ok", "since": "2026-11-01", "until": "2026-11-30", "sources": []}

    monkeypatch.setattr(runner, "run_sync", fake_run_sync)
    code = runner.main(
        [
            "--sources",
            "garmin,ai_context",
            "github",
            "--since",
            "2026-11-01",
            "--until",
            "2026-11-30",
            "--db",
            str(tmp_path / "cli.db"),
            "--json",
        ]
    )
    assert code == 0
    assert calls["sources"] == ["garmin", "ai_context", "github"]
    assert calls["db_path"] == str(tmp_path / "cli.db")
    assert '"status": "ok"' in capsys.readouterr().out
