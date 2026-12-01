"""Runtime configuration.

Everything is read from environment variables so the same code runs on
Windows, WSL2 and in Docker without editing tracked files.  Secrets are never
written to the database or logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from pathlib import Path

try:  # Windows Python ships no tz database; fall back to the fixed JST offset.
    from zoneinfo import ZoneInfo

    JST: tzinfo = ZoneInfo("Asia/Tokyo")
except Exception:  # pragma: no cover - depends on the platform
    JST = timezone(timedelta(hours=9), "JST")

SOURCE_GARMIN = "garmin"
SOURCE_AI = "ai_context"
SOURCE_GITHUB = "github"
KNOWN_SOURCES = (SOURCE_GARMIN, SOURCE_AI, SOURCE_GITHUB)

SOURCE_LABELS = {
    SOURCE_GARMIN: "Garmin",
    SOURCE_AI: "AI会話",
    SOURCE_GITHUB: "GitHub",
}


def load_env_file(path: str | Path | None = None) -> None:
    """Load ``.env`` for local runs without overriding real environment values.

    Docker passes variables with ``env_file`` and tests set them explicitly, so
    the file is optional.  Loading is done by the API lifespan and the sync CLI,
    not at import time, to keep library imports free of side effects.
    """
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv is listed in requirements.txt
        return
    if path is None and "PYTEST_CURRENT_TEST" in os.environ:
        # Keep the developer's real .env (tokens, data paths) out of test runs.
        return
    candidate = Path(path) if path else Path(__file__).resolve().parents[1] / ".env"
    if candidate.is_file():
        load_dotenv(candidate, override=False)


EVENT_TYPE_LABELS = {
    "garmin_daily": "日次サマリー",
    "garmin_activity": "アクティビティ",
    "garmin_direct": "Garmin直接同期",
    "conversation_summary": "会話要約",
    "commit": "コミット",
    "issue_opened": "Issue作成",
    "issue_closed": "Issueクローズ",
    "pull_request_opened": "PR作成",
    "pull_request_merged": "PRマージ",
}


def _env_path(name: str, default: Path | None) -> Path | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return Path(raw.strip()).expanduser()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_list(name: str) -> tuple[str, ...]:
    raw = os.getenv(name)
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Config:
    db_path: Path
    ai_context_dir: Path
    garmin_drive_dir: Path | None
    github_token: str | None
    github_user: str | None
    github_repos: tuple[str, ...]
    github_exclude_repos: tuple[str, ...]
    github_include_private: bool
    github_include_forks: bool
    github_oss_search: bool
    github_max_repos: int
    default_since_days: int
    timezone: tzinfo

    @property
    def has_github_token(self) -> bool:
        return bool(self.github_token)

    def public_dict(self) -> dict:
        """Configuration that is safe to show in the UI (no secrets)."""
        return {
            "dbPath": str(self.db_path),
            "aiContextDir": str(self.ai_context_dir),
            "garminDriveDir": str(self.garmin_drive_dir) if self.garmin_drive_dir else None,
            "githubUser": self.github_user,
            "githubRepos": list(self.github_repos),
            "githubIncludePrivate": self.github_include_private,
            "githubIncludeForks": self.github_include_forks,
            "githubOssSearch": self.github_oss_search,
            "githubTokenConfigured": self.has_github_token,
            "defaultSinceDays": self.default_since_days,
            "timezone": str(self.timezone),
        }


def load_config() -> Config:
    return Config(
        db_path=_env_path("LIFEGRAPH_DB", Path("data/life.db")) or Path("data/life.db"),
        ai_context_dir=_env_path("LIFEGRAPH_AI_CONTEXT_DIR", Path.home() / "AI-Context")
        or Path.home() / "AI-Context",
        garmin_drive_dir=_env_path("LIFEGRAPH_GARMIN_DRIVE_DIR", None),
        github_token=(os.getenv("GITHUB_TOKEN") or "").strip() or None,
        github_user=(os.getenv("GITHUB_USER") or "").strip() or None,
        github_repos=_env_list("LIFEGRAPH_GITHUB_REPOS"),
        github_exclude_repos=_env_list("LIFEGRAPH_GITHUB_EXCLUDE_REPOS"),
        github_include_private=_env_bool("LIFEGRAPH_GITHUB_INCLUDE_PRIVATE", False),
        github_include_forks=_env_bool("LIFEGRAPH_GITHUB_INCLUDE_FORKS", False),
        github_oss_search=_env_bool("LIFEGRAPH_GITHUB_OSS_SEARCH", True),
        github_max_repos=_env_int("LIFEGRAPH_GITHUB_MAX_REPOS", 100),
        default_since_days=_env_int("LIFEGRAPH_DEFAULT_SINCE_DAYS", 30),
        timezone=JST,
    )
