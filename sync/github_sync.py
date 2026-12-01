"""Legacy GitHub sync entry point.

The old implementation guessed "deep work" from PushEvent counts and wrote it
into ``daily_metrics.deepwork``.  That value was not a real measure and was
lost whenever the target day had no row.  The unified sync in
``sync.github`` now records commits, issues and pull requests as events.

This wrapper keeps ``python -m sync.github_sync`` working for existing cron
jobs.  It syncs today only.
"""

from __future__ import annotations

from app.config import load_config
from app.db import get_conn, init_db
from app.timeutil import today_jst

from .github import sync as sync_github


def sync() -> dict:
    conn = get_conn()
    init_db()
    today = today_jst().isoformat()
    result = sync_github(conn, load_config(), today, today)
    conn.close()
    return result.to_dict()


if __name__ == "__main__":
    print(sync())
