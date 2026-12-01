"""GitHub adapter (commits, issues, pull requests, OSS contributions).

Design notes
------------
* All calls are read-only and use the REST API with the token from
  ``GITHUB_TOKEN``.  Nothing is written back to GitHub.
* Pagination uses ``per_page=100`` and stops on a short page.  Search results
  are capped at 1,000 items by GitHub; we stop there.
* Rate limits are handled explicitly: when the primary limit is exhausted we
  wait for the reset if it is close, otherwise we stop cleanly and report it.
  Secondary limits and 5xx responses are retried with a backoff.
* One repository failing (404, empty, or inaccessible) does not abort the
  sync; the failure is reported as a warning.
"""

from __future__ import annotations

import fnmatch
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from urllib.parse import urlparse

import requests

from app.repository import Event, upsert_events
from app.timeutil import day_of, iso_jst, parse_iso, to_jst

from .base import SyncResult

SOURCE = "github"
PRIORITY = 20
API_ROOT = "https://api.github.com"
PER_PAGE = 100
SEARCH_LIMIT = 1000
COMMIT_MESSAGE_LIMIT = 2000


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RateLimitError(GitHubError):
    pass


@dataclass
class RepoInfo:
    full_name: str
    private: bool = False
    fork: bool = False
    default_branch: str | None = None


def _iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _jst_bound(day: str, *, end: bool = False) -> datetime:
    parsed = date.fromisoformat(day)
    moment = dtime(23, 59, 59) if end else dtime(0, 0, 0)
    return datetime.combine(parsed, moment, tzinfo=timezone(timedelta(hours=9)))


def _search_day(day: str, delta: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()


def _repo_from_url(url: str | None) -> str | None:
    if not url:
        return None
    path = urlparse(url).path.strip("/")
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "repos":
        return f"{parts[1]}/{parts[2]}"
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return None


class GitHubClient:
    def __init__(
        self,
        token: str,
        *,
        session=None,
        api_root: str = API_ROOT,
        timeout: int = 30,
        max_retries: int = 3,
        max_wait_seconds: float = 60.0,
        sleep=time.sleep,
        clock=time.time,
    ) -> None:
        self.token = token
        self.api_root = api_root.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.max_wait_seconds = max_wait_seconds
        self.sleep = sleep
        self.clock = clock
        self.remaining: int | None = None
        self.reset_epoch: float | None = None
        self.session = session or requests.Session()
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "life-graph/0.1",
            "Authorization": f"Bearer {token}",
        }

    # -- transport -------------------------------------------------
    def _update_rate(self, response) -> None:
        remaining = response.headers.get("X-RateLimit-Remaining")
        reset = response.headers.get("X-RateLimit-Reset")
        if remaining is not None:
            try:
                self.remaining = int(remaining)
            except ValueError:
                self.remaining = None
        if reset is not None:
            try:
                self.reset_epoch = float(reset)
            except ValueError:
                self.reset_epoch = None

    def _wait_for_reset(self) -> None:
        if self.remaining is None or self.remaining > 0:
            return
        wait = 1.0
        if self.reset_epoch is not None:
            wait = max(1.0, self.reset_epoch - self.clock() + 1.0)
        if wait > self.max_wait_seconds:
            raise RateLimitError(
                f"GitHub API のレート制限に達しました。約 {int(wait)} 秒後に再試行してください。"
            )
        self.sleep(wait)

    def _retry_after(self, response) -> float | None:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return float(header)
            except ValueError:
                return None
        if self.remaining == 0 and self.reset_epoch is not None:
            return max(1.0, self.reset_epoch - self.clock() + 1.0)
        return None

    def _request(self, url: str, params: dict | None = None):
        clean = {key: value for key, value in (params or {}).items() if value is not None}
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._wait_for_reset()
            try:
                response = self.session.get(
                    url, headers=self.headers, params=clean, timeout=self.timeout
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise GitHubError(f"GitHub API に接続できません: {exc}") from exc
                self.sleep(min(2**attempt, 8))
                continue

            self._update_rate(response)
            status = response.status_code
            if status < 300:
                return response
            if status == 401:
                raise GitHubError(
                    "GitHub の認証に失敗しました (401)。GITHUB_TOKEN を確認してください。", status=401
                )
            if status in (403, 429):
                body = response.text.lower()
                rate_limited = (
                    status == 429
                    or self.remaining == 0
                    or "rate limit" in body
                    or "secondary rate limit" in body
                )
                wait = self._retry_after(response)
                if rate_limited:
                    if wait is not None and wait <= self.max_wait_seconds and attempt < self.max_retries:
                        self.sleep(wait)
                        continue
                    raise RateLimitError(
                        "GitHub API のレート制限に達しました。時間をおいて再同期してください。",
                        status=status,
                    )
                if attempt < self.max_retries:
                    self.sleep(min(2**attempt, 8))
                    continue
            if status >= 500 and attempt < self.max_retries:
                self.sleep(min(2**attempt, 8))
                continue
            raise GitHubError(
                f"GitHub API エラー {status}: {url} {response.text[:300]}", status=status
            )
        raise GitHubError(f"GitHub API に接続できません: {last_error}")

    def _paginate(self, path: str, params: dict | None = None, *, search: bool = False) -> list[dict]:
        items: list[dict] = []
        page = 1
        while True:
            response = self._request(
                f"{self.api_root}{path}",
                {**(params or {}), "per_page": PER_PAGE, "page": page},
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise GitHubError(f"GitHub API の応答を解釈できません: {path}") from exc
            if search:
                if not isinstance(payload, dict):
                    raise GitHubError(f"GitHub API の応答を解釈できません: {path}")
                batch = payload.get("items") or []
                total = payload.get("total_count")
            else:
                if not isinstance(payload, list):
                    raise GitHubError(f"GitHub API の応答を解釈できません: {path}")
                batch = payload
                total = None
            items.extend(batch)
            if len(batch) < PER_PAGE:
                break
            if search and len(items) >= min(SEARCH_LIMIT, total or SEARCH_LIMIT):
                break
            if len(items) >= SEARCH_LIMIT:
                break
            page += 1
        return items

    # -- reads -----------------------------------------------------
    def list_repos(
        self,
        *,
        include_private: bool,
        include_forks: bool,
        exclude: tuple[str, ...] = (),
        limit: int = 100,
    ) -> list[RepoInfo]:
        raw = self._paginate(
            "/user/repos",
            {"affiliation": "owner,collaborator,organization_member", "sort": "pushed", "direction": "desc"},
        )
        repos: list[RepoInfo] = []
        seen: set[str] = set()
        for item in raw:
            full_name = item.get("full_name")
            if not full_name or full_name.lower() in seen:
                continue
            seen.add(full_name.lower())
            if item.get("private") and not include_private:
                continue
            if item.get("fork") and not include_forks:
                continue
            if any(fnmatch.fnmatch(full_name.lower(), pattern.lower()) for pattern in exclude):
                continue
            repos.append(
                RepoInfo(
                    full_name=full_name,
                    private=bool(item.get("private")),
                    fork=bool(item.get("fork")),
                    default_branch=item.get("default_branch"),
                )
            )
            if len(repos) >= limit:
                break
        return repos

    def repo_commits(self, repo: str, since: datetime, until: datetime, author: str) -> list[dict]:
        return self._paginate(
            f"/repos/{repo}/commits",
            {
                "since": _iso_z(since),
                "until": _iso_z(until),
                "author": author,
            },
        )

    def repo_issues(self, repo: str, since: datetime) -> list[dict]:
        return self._paginate(
            f"/repos/{repo}/issues",
            {"state": "all", "since": _iso_z(since), "sort": "updated", "direction": "desc"},
        )

    def search_commits(self, author: str, since: str, until: str) -> list[dict]:
        query = f"author:{author} committer-date:{since}..{until}"
        return self._paginate(
            "/search/commits",
            {"q": query, "sort": "committer-date", "order": "desc"},
            search=True,
        )

    def search_created_issues(self, author: str, since: str, until: str) -> list[dict]:
        query = f"author:{author} type:issue created:{since}..{until}"
        return self._paginate(
            "/search/issues", {"q": query, "sort": "created", "order": "desc"}, search=True
        )

    def search_created_pulls(self, author: str, since: str, until: str) -> list[dict]:
        query = f"author:{author} type:pr created:{since}..{until}"
        return self._paginate(
            "/search/issues", {"q": query, "sort": "created", "order": "desc"}, search=True
        )

    def search_merged_pulls(self, author: str, since: str, until: str) -> list[dict]:
        query = f"author:{author} type:pr is:merged merged:{since}..{until}"
        return self._paginate(
            "/search/issues", {"q": query, "sort": "updated", "order": "desc"}, search=True
        )


# -- mapping -------------------------------------------------------
def _first_line(message: str | None) -> str:
    text = (message or "").strip()
    line = re.split(r"\r?\n", text, maxsplit=1)[0].strip()
    return line[:160]


def _is_oss(repo: str | None, user: str) -> bool:
    if not repo:
        return False
    owner = repo.split("/", 1)[0]
    return bool(owner) and owner.lower() != user.lower()


def _is_private(repo: str | None, private_repos: set[str], explicit: bool | None = None) -> bool | None:
    if explicit is not None:
        return explicit
    if not repo:
        return None
    return repo in private_repos


def commit_event(item: dict, user: str, private_repos: set[str]) -> Event | None:
    commit = item.get("commit") or {}
    sha = item.get("sha")
    if not sha:
        return None
    author_block = commit.get("author") or {}
    moment = parse_iso(author_block.get("date") or (commit.get("committer") or {}).get("date"))
    if moment is None:
        return None
    repo = (
        (item.get("repository") or {}).get("full_name")
        or _repo_from_url(item.get("html_url"))
        or ""
    )
    message = commit.get("message") or ""
    title = _first_line(message) or f"commit {sha[:7]}"
    metadata = {
        "repo": repo,
        "sha": sha,
        "url": item.get("html_url"),
        "message": message[:COMMIT_MESSAGE_LIMIT],
        "author": (item.get("author") or {}).get("login"),
        "is_oss": _is_oss(repo, user),
        "is_private": _is_private(repo, private_repos, (item.get("repository") or {}).get("private")),
    }
    summary = f"{repo} · {sha[:7]}" if repo else sha[:7]
    return Event(
        source=SOURCE,
        external_id=f"commit:{sha}",
        event_type="commit",
        day=day_of(moment) or "",
        title=title,
        summary=summary,
        occurred_at=iso_jst(moment),
        time_known=True,
        metadata=metadata,
        source_ref=item.get("html_url"),
        priority=PRIORITY,
    )


def _issue_repo(item: dict) -> str:
    repository = item.get("repository") or {}
    return repository.get("full_name") or _repo_from_url(item.get("repository_url")) or ""


def _labels(item: dict) -> list[str]:
    return [label.get("name", "") for label in item.get("labels") or [] if label.get("name")]


def _moment(item: dict, field: str) -> str | None:
    if field == "merged_at":
        return (item.get("pull_request") or {}).get("merged_at") or item.get("merged_at")
    return item.get(field)


def issue_event(
    item: dict,
    event_type: str,
    moment_field: str,
    user: str,
    private_repos: set[str],
) -> Event | None:
    moment_raw = _moment(item, moment_field)
    if not moment_raw:
        return None
    if item.get("user", {}).get("login", "").lower() != user.lower():
        return None
    moment = parse_iso(moment_raw)
    if moment is None:
        return None
    repo = _issue_repo(item)
    number = item.get("number")
    if number is None:
        return None
    title = (item.get("title") or "").strip() or f"#{number}"
    metadata = {
        "repo": repo,
        "number": number,
        "url": item.get("html_url"),
        "state": item.get("state"),
        "labels": _labels(item),
        "created_at": item.get("created_at"),
        "closed_at": item.get("closed_at"),
        "merged_at": (item.get("pull_request") or {}).get("merged_at"),
        "is_oss": _is_oss(repo, user),
        "is_private": _is_private(repo, private_repos, (item.get("repository") or {}).get("private")),
    }
    summary_parts = [f"{repo} #{number}" if repo else f"#{number}"]
    if event_type == "pull_request_merged":
        summary_parts.append("merged")
    elif event_type == "issue_closed":
        summary_parts.append("closed")
    labels = _labels(item)
    if labels:
        summary_parts.append(", ".join(labels[:3]))
    return Event(
        source=SOURCE,
        external_id=f"{event_type}:{repo}#{number}",
        event_type=event_type,
        day=day_of(moment) or "",
        title=title[:160],
        summary=" · ".join(summary_parts),
        occurred_at=iso_jst(moment),
        time_known=True,
        metadata=metadata,
        source_ref=item.get("html_url"),
        priority=PRIORITY,
    )


def _in_range(event: Event, since: str, until: str) -> bool:
    return bool(event.day) and since <= event.day <= until


def _dedupe(events: list[Event]) -> list[Event]:
    seen: dict[str, Event] = {}
    for event in events:
        if not event.day:
            continue
        key = event.external_id
        if key not in seen:
            seen[key] = event
    return list(seen.values())


def sync_github(conn, cfg, since: str, until: str) -> SyncResult:
    result = SyncResult(source=SOURCE, status="ok", since=since, until=until)
    if not cfg.github_token:
        result.status = "skipped"
        result.error = "GITHUB_TOKEN が未設定のため GitHub の同期をスキップしました"
        return result
    if not cfg.github_user:
        result.status = "skipped"
        result.error = "GITHUB_USER が未設定のため GitHub の同期をスキップしました"
        return result

    user = cfg.github_user
    client = GitHubClient(cfg.github_token)
    since_dt = _jst_bound(since)
    until_dt = _jst_bound(until, end=True)
    # Wide search window (GitHub dates are UTC); JST filtering below decides.
    search_since = _search_day(since, -1)
    search_until = _search_day(until, 1)

    events: list[Event] = []
    errors: list[str] = []
    stopped_early = False
    private_repos: set[str] = set()

    try:
        if cfg.github_repos:
            repos = [
                RepoInfo(full_name=name)
                for name in cfg.github_repos
                if not any(
                    fnmatch.fnmatch(name.lower(), pattern.lower())
                    for pattern in cfg.github_exclude_repos
                )
            ]
        else:
            repos = client.list_repos(
                include_private=cfg.github_include_private,
                include_forks=cfg.github_include_forks,
                exclude=cfg.github_exclude_repos,
                limit=cfg.github_max_repos,
            )
            private_repos = {repo.full_name for repo in repos if repo.private}

        for repo in repos:
            try:
                commits = client.repo_commits(repo.full_name, since_dt, until_dt, user)
                result.seen += len(commits)
                for item in commits:
                    event = commit_event(item, user, private_repos)
                    if event and _in_range(event, since, until):
                        events.append(event)

                issues = client.repo_issues(repo.full_name, since_dt)
                result.seen += len(issues)
                for item in issues:
                    if item.get("pull_request"):
                        opened = issue_event(item, "pull_request_opened", "created_at", user, private_repos)
                        if opened and _in_range(opened, since, until):
                            events.append(opened)
                        merged_at = (item.get("pull_request") or {}).get("merged_at")
                        if merged_at:
                            merged = issue_event(item, "pull_request_merged", "merged_at", user, private_repos)
                            if merged and _in_range(merged, since, until):
                                events.append(merged)
                    else:
                        opened = issue_event(item, "issue_opened", "created_at", user, private_repos)
                        if opened and _in_range(opened, since, until):
                            events.append(opened)
                        if item.get("closed_at"):
                            closed = issue_event(item, "issue_closed", "closed_at", user, private_repos)
                            if closed and _in_range(closed, since, until):
                                events.append(closed)
            except RateLimitError as exc:
                errors.append(str(exc))
                stopped_early = True
                break
            except GitHubError as exc:
                # An empty repository answers 409 for commits; there is nothing
                # to sync yet, so it is not a warning worth surfacing.
                if exc.status == 409 and "empty" in str(exc).lower():
                    continue
                errors.append(f"{repo.full_name}: {exc}")
                continue

        if not stopped_early and cfg.github_oss_search:
            search_tasks = (
                ("commits", client.search_commits, commit_event),
                ("issues", client.search_created_issues, "issue_opened"),
                ("pulls", client.search_created_pulls, "pull_request_opened"),
                ("merged", client.search_merged_pulls, "pull_request_merged"),
            )
            for kind, fetch, mapper in search_tasks:
                try:
                    if kind == "commits":
                        raw = fetch(user, search_since, search_until)
                        result.seen += len(raw)
                        for item in raw:
                            event = mapper(item, user, private_repos)
                            if event and _in_range(event, since, until):
                                events.append(event)
                    else:
                        raw = fetch(user, search_since, search_until)
                        result.seen += len(raw)
                        moment_field = {
                            "issue_opened": "created_at",
                            "pull_request_opened": "created_at",
                            "pull_request_merged": "merged_at",
                        }[mapper]
                        for item in raw:
                            event = issue_event(item, mapper, moment_field, user, private_repos)
                            if event and _in_range(event, since, until):
                                events.append(event)
                except RateLimitError as exc:
                    errors.append(str(exc))
                    stopped_early = True
                    break
                except GitHubError as exc:
                    errors.append(f"search({kind}): {exc}")
                    continue
    except RateLimitError as exc:
        errors.append(str(exc))
        stopped_early = True
    except GitHubError as exc:
        errors.append(str(exc))

    unique = _dedupe(events)
    stats = upsert_events(conn, unique)
    conn.commit()
    result.written = stats.written
    result.unchanged = stats.unchanged
    result.skipped = stats.skipped
    result.warnings = errors
    if errors:
        result.status = "partial" if unique and stopped_early else ("failed" if not unique else "partial")
        result.error = errors[0] if not unique else f"{len(errors)} 件の問題がありました"
    return result


def sync(conn, cfg, since: str, until: str) -> SyncResult:
    return sync_github(conn, cfg, since, until)
