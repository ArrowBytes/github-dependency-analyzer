"""Offline tests for GitHubClient, using a stub session that returns canned HTTP responses."""

from pathlib import Path
from typing import Any

import pytest
import requests

from analyzer import github_client
from analyzer.errors import GitHubAPIError, RepoNotFoundOrPrivate
from analyzer.github_client import GitHubClient

REPO_URL = "https://api.github.com/repos/octo/demo"
SHA = "abc1234def5678abc1234def5678abc1234def56"


class StubResponse:
    """The few parts of requests.Response our client uses."""

    def __init__(self, status_code: int, json_data: Any = None, content: bytes = b"") -> None:
        """Store a canned status code, JSON body and raw bytes."""
        self.status_code = status_code
        self._json_data = json_data
        self.content = content

    def json(self) -> Any:
        """Return the canned JSON body."""
        return self._json_data


class StubSession:
    """Pretends to be requests.Session: returns a canned response per URL (404 if unknown)."""

    def __init__(self, responses: dict[str, StubResponse] | None = None) -> None:
        """Store the canned responses and start an empty list of requested URLs."""
        self.headers: dict[str, str] = {}
        self.responses = responses or {}
        self.requested: list[str] = []

    def get(self, url: str, timeout: float) -> StubResponse:
        """Record the URL and return its canned response."""
        self.requested.append(url)
        return self.responses.get(url, StubResponse(404))


class TimeoutSession(StubSession):
    """A session whose every request times out."""

    def get(self, url: str, timeout: float) -> StubResponse:
        """Always raise a timeout, like a slow network."""
        raise requests.Timeout("too slow")


def repo_json(private: bool = False) -> dict[str, Any]:
    """A minimal GET /repos/{owner}/{repo} answer."""
    return {
        "owner": {"login": "octo"},
        "name": "demo",
        "default_branch": "main",
        "private": private,
        "archived": False,
        "fork": False,
    }


def test_token_goes_only_into_authorization_header() -> None:
    """With a token, requests carry it as a Bearer header."""
    session = StubSession()
    client = GitHubClient(token="test-token", session=session)
    assert session.headers["Authorization"] == "Bearer test-token"
    assert client.has_token


def test_no_token_means_no_authorization_header() -> None:
    """Without a token, no Authorization header is sent."""
    session = StubSession()
    client = GitHubClient(token=None, session=session)
    assert "Authorization" not in session.headers
    assert not client.has_token


def test_from_env_reads_token_from_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """from_env() reads GITHUB_TOKEN from the .env file."""
    env_file = tmp_path / ".env"
    env_file.write_text("GITHUB_TOKEN=test-token-from-file\n")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_client, "ENV_FILE", env_file)
    assert GitHubClient.from_env().has_token


def test_get_repo_returns_default_branch() -> None:
    """A public repo gives its owner, name and default branch."""
    session = StubSession({REPO_URL: StubResponse(200, repo_json())})
    info = GitHubClient(session=session).get_repo("octo", "demo")
    assert (info.owner, info.repo, info.default_branch) == ("octo", "demo", "main")


def test_get_repo_rejects_private_repo() -> None:
    """A private repo is rejected even if GitHub answers 200."""
    session = StubSession({REPO_URL: StubResponse(200, repo_json(private=True))})
    with pytest.raises(RepoNotFoundOrPrivate):
        GitHubClient(session=session).get_repo("octo", "demo")


def test_get_repo_404_means_not_found_or_private() -> None:
    """HTTP 404 becomes RepoNotFoundOrPrivate."""
    with pytest.raises(RepoNotFoundOrPrivate):
        GitHubClient(session=StubSession()).get_repo("octo", "demo")


def test_server_error_becomes_github_api_error() -> None:
    """HTTP 500 becomes GitHubAPIError (HTTP 502 for our users)."""
    session = StubSession({REPO_URL: StubResponse(500)})
    with pytest.raises(GitHubAPIError) as caught:
        GitHubClient(session=session).get_repo("octo", "demo")
    assert caught.value.http_status == 502


def test_network_timeout_becomes_github_api_error() -> None:
    """A timeout becomes GitHubAPIError instead of crashing."""
    with pytest.raises(GitHubAPIError):
        GitHubClient(session=TimeoutSession()).get_repo("octo", "demo")


def test_get_commit_returns_sha_date_and_message() -> None:
    """The commit endpoint gives the snapshot's SHA, date and message."""
    body = {"sha": SHA, "commit": {"committer": {"date": "2026-11-28T10:14:00Z"}, "message": "Fix"}}
    session = StubSession({f"{REPO_URL}/commits/main": StubResponse(200, body)})
    commit = GitHubClient(session=session).get_commit("octo", "demo", "main")
    assert (commit.sha, commit.date, commit.message) == (SHA, "2026-11-28T10:14:00Z", "Fix")


def test_get_tree_lists_paths_and_truncated_flag() -> None:
    """The tree endpoint gives every path with type and size."""
    body = {
        "tree": [
            {"path": "src", "type": "tree"},
            {"path": "requirements.txt", "type": "blob", "size": 42},
        ],
        "truncated": True,
    }
    session = StubSession({f"{REPO_URL}/git/trees/{SHA}?recursive=1": StubResponse(200, body)})
    tree = GitHubClient(session=session).get_tree("octo", "demo", SHA)
    assert [(e.path, e.type, e.size) for e in tree.entries] == [
        ("src", "tree", None),
        ("requirements.txt", "blob", 42),
    ]
    assert tree.truncated


def test_get_file_text_downloads_by_sha_and_strips_bom() -> None:
    """Files come from raw.githubusercontent.com at the exact SHA; a UTF-8 BOM is removed."""
    raw_url = f"https://raw.githubusercontent.com/octo/demo/{SHA}/requirements.txt"
    session = StubSession({raw_url: StubResponse(200, content=b"\xef\xbb\xbfflask\n")})
    text = GitHubClient(session=session).get_file_text("octo", "demo", SHA, "requirements.txt")
    assert text == "flask\n"
    assert session.requested == [raw_url]


def test_get_file_text_failure_raises_github_api_error() -> None:
    """A failed download raises GitHubAPIError naming the file."""
    with pytest.raises(GitHubAPIError, match="requirements.txt"):
        GitHubClient(session=StubSession()).get_file_text("octo", "demo", SHA, "requirements.txt")
