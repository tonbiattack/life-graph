"""Shared pytest fixtures (no network, no real user data)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Config, JST  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.repository import Event  # noqa: E402


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "life.db"


@pytest.fixture
def conn(db_path: Path):
    init_db(db_path)
    connection = get_conn(db_path)
    yield connection
    connection.close()


@pytest.fixture
def make_config(tmp_path: Path):
    def factory(**overrides) -> Config:
        values = dict(
            db_path=tmp_path / "life.db",
            ai_context_dir=tmp_path / "AI-Context",
            garmin_drive_dir=None,
            github_token=None,
            github_user=None,
            github_repos=(),
            github_exclude_repos=(),
            github_include_private=False,
            github_include_forks=True,
            github_oss_search=True,
            github_max_repos=100,
            default_since_days=30,
            timezone=JST,
        )
        values.update(overrides)
        return Config(**values)

    return factory


@pytest.fixture
def make_event():
    def factory(**overrides) -> Event:
        values = dict(
            source="test",
            external_id="test:1",
            event_type="note",
            day="2026-11-30",
            title="テストイベント",
            summary="",
            occurred_at=None,
            time_known=False,
            metadata={},
            source_ref=None,
            priority=0,
        )
        values.update(overrides)
        return Event(**values)

    return factory
