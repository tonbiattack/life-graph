from __future__ import annotations

import os

from app.config import load_env_file


def _cleanup(name: str) -> None:
    os.environ.pop(name, None)


def test_load_env_file_reads_values_from_the_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("LIFEGRAPH_TEST_FROM_FILE=hello\n", encoding="utf-8")
    _cleanup("LIFEGRAPH_TEST_FROM_FILE")
    try:
        load_env_file(env_file)
        assert os.environ["LIFEGRAPH_TEST_FROM_FILE"] == "hello"
    finally:
        _cleanup("LIFEGRAPH_TEST_FROM_FILE")


def test_load_env_file_does_not_override_existing_environment(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("LIFEGRAPH_TEST_KEEP=from-file\n", encoding="utf-8")
    monkeypatch.setenv("LIFEGRAPH_TEST_KEEP", "from-env")
    load_env_file(env_file)
    assert os.environ["LIFEGRAPH_TEST_KEEP"] == "from-env"


def test_load_env_file_accepts_quoted_values(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text('LIFEGRAPH_TEST_QUOTED="hello world"\n', encoding="utf-8")
    _cleanup("LIFEGRAPH_TEST_QUOTED")
    try:
        load_env_file(env_file)
        assert os.environ["LIFEGRAPH_TEST_QUOTED"] == "hello world"
    finally:
        _cleanup("LIFEGRAPH_TEST_QUOTED")


def test_load_env_file_is_optional(tmp_path):
    # A missing file must not raise: Docker and CI provide real env vars.
    load_env_file(tmp_path / "does-not-exist.env")
