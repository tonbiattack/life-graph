from __future__ import annotations

import pytest

from sync import github as github_module
from sync.github import (
    GitHubClient,
    GitHubError,
    RateLimitError,
    RepoInfo,
    commit_event,
    issue_event,
    sync_github,
)

COMMIT = {
    "sha": "abc1234567890",
    "commit": {
        "author": {"name": "Alice", "date": "2026-11-30T01:00:00Z"},
        "committer": {"date": "2026-11-30T01:00:00Z"},
        "message": "feat: add timeline\n\nLonger body",
    },
    "html_url": "https://github.com/alice/life-graph/commit/abc1234567890",
    "author": {"login": "alice"},
}

ISSUE = {
    "number": 7,
    "title": "睡眠データが重複する",
    "state": "closed",
    "user": {"login": "alice"},
    "created_at": "2026-11-28T00:00:00Z",
    "closed_at": "2026-11-30T00:00:00Z",
    "html_url": "https://github.com/alice/life-graph/issues/7",
    "labels": [{"name": "bug"}],
    "repository_url": "https://api.github.com/repos/alice/life-graph",
}

PR = {
    "number": 8,
    "title": "Add GitHub adapter",
    "state": "closed",
    "user": {"login": "alice"},
    "created_at": "2026-11-29T00:00:00Z",
    "closed_at": "2026-11-30T02:00:00Z",
    "html_url": "https://github.com/alice/life-graph/pull/8",
    "labels": [],
    "pull_request": {"merged_at": "2026-11-30T02:00:00Z"},
    "repository_url": "https://api.github.com/repos/alice/life-graph",
}


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {})})
        return self.handler(url, params or {}, len(self.calls))


def test_commit_event_maps_to_jst_and_metadata():
    event = commit_event(COMMIT, "alice", {"alice/life-graph"})
    assert event is not None
    assert event.external_id == "commit:abc1234567890"
    assert event.day == "2026-11-30"
    assert event.occurred_at == "2026-11-30T10:00:00+09:00"
    assert event.title == "feat: add timeline"
    assert event.metadata["repo"] == "alice/life-graph"
    assert event.metadata["is_oss"] is False
    assert event.metadata["is_private"] is True
    assert event.metadata["message"].endswith("Longer body")


def test_issue_and_pr_events_are_scoped_to_author():
    opened = issue_event(ISSUE, "issue_opened", "created_at", "alice", set())
    closed = issue_event(ISSUE, "issue_closed", "closed_at", "alice", set())
    assert opened is not None and opened.day == "2026-11-28"
    assert closed is not None and closed.day == "2026-11-30"
    assert opened.external_id == "issue_opened:alice/life-graph#7"
    assert opened.metadata["labels"] == ["bug"]

    merged = issue_event(PR, "pull_request_merged", "merged_at", "alice", set())
    assert merged is not None
    assert merged.day == "2026-11-30"
    assert merged.summary.endswith("merged")

    other = dict(ISSUE, user={"login": "bob"})
    assert issue_event(other, "issue_opened", "created_at", "alice", set()) is None


def test_repository_url_is_not_mistaken_for_owner_repo():
    assert github_module._repo_from_url("https://api.github.com/repos/alice/life-graph") == "alice/life-graph"
    assert github_module._repo_from_url("https://github.com/alice/life-graph/issues/1") == "alice/life-graph"


def test_pagination_requests_page_two_only_after_full_page():
    page_one = [{"sha": str(index)} for index in range(100)]

    def handler(url, params, call):
        if params["page"] == 1:
            return FakeResponse(200, page_one)
        return FakeResponse(200, [{"sha": "last"}])

    client = GitHubClient("token", session=FakeSession(handler))
    items = client._paginate("/repos/alice/life-graph/commits")
    assert len(items) == 101
    assert len(client.session.calls) == 2
    assert client.session.calls[1]["params"]["page"] == 2


def test_rate_limit_raises_without_waiting_when_reset_is_far_away():
    sleeps = []

    def handler(url, params, call):
        return FakeResponse(
            403,
            {"message": "API rate limit exceeded"},
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"},
            text="API rate limit exceeded",
        )

    client = GitHubClient("token", session=FakeSession(handler), sleep=sleeps.append)
    with pytest.raises(RateLimitError):
        client._request("https://api.github.com/user/repos")
    assert sleeps == []


def test_server_error_is_retried():
    sleeps = []

    def handler(url, params, call):
        if call == 1:
            return FakeResponse(502, {}, text="bad gateway")
        return FakeResponse(200, [{"ok": True}])

    client = GitHubClient("token", session=FakeSession(handler), sleep=sleeps.append)
    response = client._request("https://api.github.com/repos/a/b/commits")
    assert response.status_code == 200
    assert sleeps == [1]


def test_authentication_error_is_explicit():
    client = GitHubClient(
        "bad", session=FakeSession(lambda url, params, call: FakeResponse(401, {}, text="Bad credentials"))
    )
    with pytest.raises(GitHubError, match="401"):
        client._request("https://api.github.com/user")


class FakeClient:
    def __init__(self, token):
        self.token = token
        self.repo_calls = []
        self.search_calls = []

    def list_repos(self, *, include_private, include_forks, exclude=(), limit=100):
        repos = [
            RepoInfo("alice/life-graph", private=False),
            RepoInfo("alice/secret", private=True),
        ]
        if not include_private:
            repos = [repo for repo in repos if not repo.private]
        return repos

    def repo_commits(self, repo, since, until, author):
        self.repo_calls.append(repo)
        return [COMMIT] if repo == "alice/life-graph" else []

    def repo_issues(self, repo, since):
        return [ISSUE, PR]

    def search_commits(self, author, since, until):
        self.search_calls.append("commits")
        return [
            {
                "sha": "def456",
                "commit": {
                    "author": {"date": "2026-11-30T05:00:00Z"},
                    "message": "docs: fix typo",
                },
                "html_url": "https://github.com/oss/project/commit/def456",
                "author": {"login": "alice"},
                "repository": {"full_name": "oss/project", "private": False},
            }
        ]

    def search_created_issues(self, author, since, until):
        self.search_calls.append("issues")
        return []

    def search_created_pulls(self, author, since, until):
        self.search_calls.append("pulls")
        return []

    def search_merged_pulls(self, author, since, until):
        self.search_calls.append("merged")
        return []


def test_sync_collects_all_event_types_and_filters_private(conn, monkeypatch, make_config):
    monkeypatch.setattr(github_module, "GitHubClient", FakeClient)
    config = make_config(github_token="token", github_user="alice", github_include_private=False)
    result = sync_github(conn, config, "2026-11-28", "2026-11-30")

    assert result.status == "ok"
    rows = conn.execute("SELECT event_type, source, day FROM events ORDER BY event_type").fetchall()
    types = {row["event_type"] for row in rows}
    assert types == {
        "commit",
        "issue_opened",
        "issue_closed",
        "pull_request_opened",
        "pull_request_merged",
    }
    assert all(row["source"] == "github" for row in rows)
    assert result.written == 6
    assert result.warnings == []

    second = sync_github(conn, config, "2026-11-28", "2026-11-30")
    assert second.unchanged == 6
    assert second.written == 0


def test_sync_oss_search_marks_contributions(conn, monkeypatch, make_config):
    monkeypatch.setattr(github_module, "GitHubClient", FakeClient)
    config = make_config(
        github_token="token",
        github_user="alice",
        github_repos=("alice/life-graph",),
    )
    result = sync_github(conn, config, "2026-11-28", "2026-11-30")
    assert result.status == "ok"
    rows = conn.execute("SELECT external_id, metadata FROM events").fetchall()
    oss = [row for row in rows if row["external_id"] == "commit:def456"]
    assert len(oss) == 1
    assert '"is_oss": true' in oss[0]["metadata"]


def test_one_failing_repository_does_not_stop_the_others(conn, monkeypatch, make_config):
    class PartialClient(FakeClient):
        def repo_commits(self, repo, since, until, author):
            if repo == "alice/broken":
                raise GitHubError("404 Not Found")
            return [COMMIT]

    monkeypatch.setattr(github_module, "GitHubClient", PartialClient)
    config = make_config(
        github_token="token",
        github_user="alice",
        github_repos=("alice/broken", "alice/life-graph"),
        github_oss_search=False,
    )
    result = sync_github(conn, config, "2026-11-28", "2026-11-30")
    assert result.status == "partial"
    assert result.written == 5
    assert any("alice/broken" in warning for warning in result.warnings)


def test_empty_repository_is_skipped_without_a_warning(conn, monkeypatch, make_config):
    class EmptyClient(FakeClient):
        def repo_commits(self, repo, since, until, author):
            if repo == "alice/empty":
                raise GitHubError(
                    "GitHub API エラー 409: https://api.github.com/repos/alice/empty/commits "
                    '{"message":"Git Repository is empty."}',
                    status=409,
                )
            return [COMMIT]

    monkeypatch.setattr(github_module, "GitHubClient", EmptyClient)
    config = make_config(
        github_token="token",
        github_user="alice",
        github_repos=("alice/empty", "alice/life-graph"),
        github_oss_search=False,
    )
    result = sync_github(conn, config, "2026-11-28", "2026-11-30")
    assert result.status == "ok"
    assert result.warnings == []
    assert result.written == 5


def test_rate_limit_stops_without_partial_writes(conn, monkeypatch, make_config):
    class LimitedClient(FakeClient):
        def repo_commits(self, repo, since, until, author):
            raise RateLimitError("rate limit")

    monkeypatch.setattr(github_module, "GitHubClient", LimitedClient)
    config = make_config(github_token="token", github_user="alice", github_repos=("alice/life-graph",))
    result = sync_github(conn, config, "2026-11-28", "2026-11-30")
    assert result.status == "failed"
    assert "rate limit" in (result.error or "")
    assert conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] == 0


def test_sync_without_credentials_is_skipped(conn, make_config):
    result = sync_github(conn, make_config(), "2026-11-01", "2026-11-30")
    assert result.status == "skipped"
    assert "GITHUB_TOKEN" in (result.error or "")
