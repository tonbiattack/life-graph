# LifeGraph

> Quantify your life like a developer.

LifeGraph turns the data you already produce — Garmin health metrics, AI
conversation summaries, and GitHub activity — into one private, self-hosted
timeline. Filter it, browse the daily heatmap, and see what actually happened
without sending your data to a third party.

Self-hosted. Private. Hackable.

---

## Features

- **One timeline, three sources** — Garmin, AI conversations, GitHub.
- **Idempotent syncing** — re-running a sync updates summaries instead of
  duplicating rows; every event has a stable `source + external_id`.
- **Honest timestamps** — daily health metrics and conversation summaries are
  stored as day-level events. LifeGraph does not invent a time of day for them.
- **Daily calendar / heatmap** — event counts per day, broken down by source.
- **Weekly and monthly totals** — switch the aggregation unit and compare
  activity across buckets.
- **Daily and monthly reports** — Markdown generated locally from the selected
  period, ready to copy into a note. No AI call is made.
- **Filters** — period, source, event type, and full-text search.
- **Sync visibility** — last attempt/success, cursor, error, and per-source
  results. One broken source does not stop the others.
- **Local SQLite** — one file to back up, no external database.

---

## Architecture

```
 Google Drive (garmin-mcp)     AI-Context (Markdown)      GitHub API
            │                          │                      │
            ▼                          ▼                      ▼
     sync/garmin_drive.py      sync/ai_context.py       sync/github.py
            └──────────────┬───────────┴──────────────────────┘
                           ▼
                    sync/runner.py
                           ▼
              SQLite: events / source_state / sync_runs
                           ▼
                  FastAPI API + web/static UI
```

`daily_metrics` is kept as a compatibility projection for the existing charts,
but `events` is the source of truth for the timeline.

---

## Quick start

Requirements: Python 3.11+ (tested on 3.12/3.13), and on Windows no tzdata
package is needed — LifeGraph falls back to a fixed +09:00 offset when the IANA
database is unavailable.

```bash
git clone https://github.com/tonbiattack/life-graph.git
cd life-graph
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # Windows: copy .env.example .env
python -m app.db              # create data/life.db
python scripts/seed_demo.py   # optional: fictional demo events
uvicorn app.api:app --reload --port 8000
```

Open <http://127.0.0.1:8000/>. The demo seeder only writes clearly fictional
data (for example `demo/project-alpha`) and never reads your accounts.
The API and `sync.runner` load `.env` automatically (Docker passes the same
variables through `env_file`).

### CLI sync

```bash
python -m sync.runner --sources garmin ai_context github --since 2026-11-01
python -m sync.runner --json
```

`--sources` defaults to all three, `--since` defaults to
`LIFEGRAPH_DEFAULT_SINCE_DAYS` (30), and `--until` defaults to today (JST).
The exit code is `0` for ok/partial/skipped and `1` when everything failed.

### Run periodically

Each successful source stores its cursor; the next run starts a few days
before it, so re-running is cheap and late-arriving data is still picked up.
Schedule the same command with the OS scheduler:

```powershell
# Windows Task Scheduler: every day at 06:00
schtasks /Create /SC DAILY /ST 06:00 /TN "LifeGraph sync" ^
  /TR "C:\path\to\life-graph\.venv\Scripts\python.exe -m sync.runner"
```

```cron
# WSL2/Linux crontab: every day at 06:00
0 6 * * * cd /home/you/life-graph && .venv/bin/python -m sync.runner >> sync.log 2>&1
```

Failed sources are recorded with their error and retried on the next run; a
failed source does not stop the others. The UI's 今すぐ同期 button calls the
same runner for an immediate re-sync.

---

## Data sources

### Garmin (Google Drive via garmin-mcp)

Point `LIFEGRAPH_GARMIN_DRIVE_DIR` at the folder that
[garmin-mcp](https://github.com/tonbiattack/garmin-mcp) writes to Google Drive:

```
Garmin/
├── daily/YYYY-MM-DD.md
└── activities/YYYY-MM-DD_<activity-id>.md
```

`daily` files provide steps, distance, resting heart rate, sleep duration and
sleep score. `activities` files add timed workout events. `weekly/` and
`monthly/` files are intentionally ignored: their totals would double-count the
daily rows.

The older direct Garmin Connect sync (`python -m sync.garmin_sync`) still works
and writes a lower-priority `garmin_direct` event, so Drive data always wins
when both are configured.

### AI conversations (AI-Context)

Point `LIFEGRAPH_AI_CONTEXT_DIR` at a checkout of your AI-Context folder. Every
Markdown file under `conversations/<source>/` becomes one day-level event:

```
AI-Context/
└── conversations/
    ├── chatgpt/2026-11-22--28.md
    ├── dsh/2026-11-30-life-graph.md
    └── muse/2026-11-30-会話まとめ.md
```

Only the first H1, the leading date, and the `要点` / `決定事項` /
`未決事項` (or English equivalents) sections are stored in `metadata`. The raw
conversation is never copied into the database, and unknown folders are accepted
as additional sources.

### GitHub

Create a fine-grained personal access token with **read-only** access to
repository contents and metadata (and Issues/Pull requests if you want those
events). Set `GITHUB_TOKEN` and `GITHUB_USER`, then choose one of:

- `LIFEGRAPH_GITHUB_REPOS=owner/repo,owner/other` — explicit list.
- leave it empty — all repositories the token can see (subject to
  `LIFEGRAPH_GITHUB_INCLUDE_PRIVATE`, `LIFEGRAPH_GITHUB_INCLUDE_FORKS`, and
  `LIFEGRAPH_GITHUB_MAX_REPOS`).
- `LIFEGRAPH_GITHUB_OSS_SEARCH=true` — additionally search public commits,
  issues, and pull requests authored by `GITHUB_USER` in other repositories.

Collected events: commits, opened/closed issues, opened and merged pull
requests. Rate limits are respected (the client waits for a nearby reset and
reports a clear error for a distant one); HTTP 5xx responses are retried.

### Configuration reference

| Variable | Default | Purpose |
| --- | --- | --- |
| `LIFEGRAPH_DB` | `data/life.db` | SQLite path |
| `LIFEGRAPH_GARMIN_DRIVE_DIR` | unset | garmin-mcp Google Drive folder |
| `LIFEGRAPH_AI_CONTEXT_DIR` | `~/AI-Context` | AI-Context checkout |
| `GITHUB_TOKEN` | unset | read-only GitHub token |
| `GITHUB_USER` | unset | GitHub login used for authorship/OSS search |
| `LIFEGRAPH_GITHUB_REPOS` | unset | comma-separated `owner/name` list |
| `LIFEGRAPH_GITHUB_EXCLUDE_REPOS` | unset | repositories to skip |
| `LIFEGRAPH_GITHUB_INCLUDE_PRIVATE` | `false` | include private repositories |
| `LIFEGRAPH_GITHUB_INCLUDE_FORKS` | `false` | include forks |
| `LIFEGRAPH_GITHUB_OSS_SEARCH` | `true` | search public OSS contributions |
| `LIFEGRAPH_GITHUB_MAX_REPOS` | `100` | repository cap |
| `LIFEGRAPH_DEFAULT_SINCE_DAYS` | `30` | default UI/sync period |
| `GARMIN_EMAIL` / `GARMIN_PASSWORD` | unset | legacy direct Garmin sync only |

Missing credentials are reported as `skipped`, not as success. `GET /api/config`
shows whether a token is configured but never returns it.

---

## API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/health` | liveness |
| GET | `/api/config` | sources, event types, non-secret settings |
| GET | `/api/events` | `start`, `end`, `source` (repeatable), `type`, `q`, `limit`, `offset` |
| GET | `/api/events/{id}` | one event with labels |
| GET | `/api/calendar` | `start`, `end` → per-day counts (max 400 days) |
| GET | `/api/summary` | totals and per-source/per-type aggregates |
| GET | `/api/aggregates` | `start`, `end`, `granularity=week\|month` → bucket counts |
| GET | `/api/report` | `date=YYYY-MM-DD` or `month=YYYY-MM` → Markdown report |
| GET | `/api/metrics` | legacy `daily_metrics` rows |
| GET | `/api/sync/status` | source state and recent runs |
| POST | `/api/sync` | `{"sources": [...], "since": "...", "until": "..."}` |

All dates are JST (`Asia/Tokyo`). Events without a known time are sorted after
timed events on the same day. Reports are generated locally as Markdown; the
UI's 日報 / 月報 buttons use the same endpoints, and no AI call is made.

---

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite covers Markdown parsing, Garmin/AI-Context/GitHub normalization,
deduplication and priorities, date boundaries, rate-limit/retry behavior, the
sync runner's failure isolation, and the API (including static UI serving).

---

## Privacy and security

- Everything runs locally or on your own server. No telemetry, no cloud
  dependency, no AI call by default.
- Do not commit `data/`, `.env`, or real health/conversation data; they are
  ignored by `.gitignore`. Use the demo seeder or fabricated fixtures only.
- Use a fine-grained read-only GitHub token. Never paste tokens into issues.
- Missing data and zero are different: absent metrics stay `NULL` in SQLite.
- Correlations shown by LifeGraph are not causation.

### Backup and restore

```bash
# backup (stop the app or use SQLite's online backup for a live DB)
python -c "import sqlite3; sqlite3.connect('data/life.db').backup(sqlite3.connect('life-backup.db'))"
# restore
copy life-backup.db data/life.db        # Windows
cp life-backup.db data/life.db          # WSL2/macOS/Linux
```

Back up your Google Drive `Garmin/` folder and the AI-Context checkout with
whatever you already use for Drive/git; LifeGraph never modifies those files.

---

## Windows and WSL2

On Windows, run the commands from PowerShell or Git Bash. If
`ZoneInfo("Asia/Tokyo")` fails because the IANA database is missing, LifeGraph
uses a fixed +09:00 offset automatically. In WSL2, access the Windows Drive
folder through `/mnt/c/Users/<you>/GoogleDrive/MyDrive/Garmin` (or your
localized path); SQLite must live on the Linux side (for example
`/home/<you>/life-graph/data/life.db`) for reliable file locking.

---

## Docker

```bash
docker compose up --build api
```

Docker Compose 2.24+ is required for the optional `env_file`; without an `.env`
the container still starts with demo/empty data. The `data/` directory is
mounted so the database survives restarts.

---

## Limitations

- Day-level sources intentionally have no time of day. Calendar and timeline
  treat them as all-day entries.
- Weekly/monthly Garmin reports are not imported to avoid double counting.
- The Telegram bot and legacy charts are unchanged; they are not required for
  the timeline.
- Only repositories visible to `GITHUB_TOKEN` are collected; private data never
  leaves the machine.

---

## License

MIT License — see [LICENSE](LICENSE).
