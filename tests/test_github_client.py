"""Offline tests for GitHubClient, using a stub session that returns canned HTTP responses."""

from pathlib import Path
from typing import Any

import pytest
import requests

from analyzer import github_client
from analyzer.errors import (
    AccessBlocked,
    EmptyRepo,
    GitHubAPIError,
    InvalidURL,
    RateLimit,
    RepoNotFoundOrPrivate,
)
from analyzer.github_client import GitHubClient, TreeEntry, check_api_status

API = "https://api.github.com"
REPO_URL = f"{API}/repos/octo/demo"
RATE_URL = f"{API}/rate_limit"
SHA = "abc1234def5678abc1234def5678abc1234def56"
RAW = f"https://raw.githubusercontent.com/octo/demo/{SHA}"
RESET_EPOCH = 1_796_000_000  # 2026-11-30 00:53:20 UTC


class StubResponse:
    """The few parts of requests.Response our client uses."""

    def __init__(
        self,
        status_code: int,
        json_data: Any = None,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        """Store a canned status code, JSON body, raw bytes and headers."""
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.headers = headers or {}

    def json(self) -> Any:
        """Return the canned JSON body."""
        return self._json_data


Reply = StubResponse | Exception


class StubSession:
    """Pretends to be requests.Session.

    Each URL maps to a list of replies, used one per request; the last one repeats.
    A reply can be an exception (e.g. a timeout), which is raised. Unknown URLs get 404.
    """

    def __init__(self, replies: dict[str, list[Reply]] | None = None) -> None:
        """Store the canned replies and start an empty list of requested URLs."""
        self.headers: dict[str, str] = {}
        self.replies = replies or {}
        self.requested: list[str] = []

    def get(self, url: str, timeout: float) -> StubResponse:
        """Record the URL and return (or raise) its next canned reply."""
        self.requested.append(url)
        queue = self.replies.get(url, [StubResponse(404)])
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def make_client(replies: dict[str, list[Reply]], token: str | None = None):
    """A client using a StubSession; returns (client, session, list of recorded waits)."""
    session = StubSession(replies)
    waits: list[float] = []
    client = GitHubClient(token=token, session=session, sleep=waits.append)
    return client, session, waits


def repo_json(owner: str = "octo", name: str = "demo", private: bool = False) -> dict[str, Any]:
    """A minimal GET /repos/{owner}/{repo} answer."""
    return {
        "owner": {"login": owner},
        "name": name,
        "default_branch": "main",
        "private": private,
        "archived": False,
        "fork": False,
    }


def rate_json(remaining: int, limit: int = 5000) -> dict[str, Any]:
    """A minimal GET /rate_limit answer."""
    return {"resources": {"core": {"remaining": remaining, "limit": limit, "reset": RESET_EPOCH}}}


# --- token handling --------------------------------------------------------------------------


def test_token_goes_only_into_authorization_header() -> None:
    """With a token, requests carry it as a Bearer header."""
    client, session, _ = make_client({}, token="test-token")
    assert session.headers["Authorization"] == "Bearer test-token"
    assert client.has_token


def test_no_token_means_no_authorization_header() -> None:
    """Without a token, no Authorization header is sent."""
    client, session, _ = make_client({})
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


# --- status codes → errors -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "headers", "error_class"),
    [
        (404, {}, RepoNotFoundOrPrivate),
        (409, {}, EmptyRepo),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(RESET_EPOCH)}, RateLimit),
        (429, {"retry-after": "60"}, RateLimit),
        (403, {}, AccessBlocked),
        (451, {}, AccessBlocked),
        (418, {}, GitHubAPIError),
    ],
)
def test_status_codes_become_the_right_error(
    status: int, headers: dict[str, str], error_class: type
) -> None:
    """Each GitHub status code maps to the error class in spec 5.3."""
    with pytest.raises(error_class):
        check_api_status(StubResponse(status, headers=headers))


def test_rate_limit_error_says_when_it_resets() -> None:
    """A rate-limit answer gives a warning that names the reset time."""
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(RESET_EPOCH)}
    with pytest.raises(RateLimit) as caught:
        check_api_status(StubResponse(403, headers=headers))
    assert "2026-11-30 00:53 UTC" in caught.value.message
    assert caught.value.severity == "warning"
    assert caught.value.http_status == 429


def test_private_repo_is_rejected() -> None:
    """A private repo is rejected even if GitHub answers 200."""
    client, _, _ = make_client({REPO_URL: [StubResponse(200, repo_json(private=True))]})
    with pytest.raises(RepoNotFoundOrPrivate, match="private"):
        client.get_repo("octo", "demo")


def test_renamed_repo_uses_the_new_name() -> None:
    """After a rename (301, followed by requests), the new owner/name from GitHub is used."""
    old_url = f"{API}/repos/old-owner/old-name"
    client, _, _ = make_client({old_url: [StubResponse(200, repo_json("octo", "demo"))]})
    info = client.get_repo("old-owner", "old-name")
    assert (info.owner, info.repo) == ("octo", "demo")


def test_unknown_branch_is_invalid_url() -> None:
    """GitHub's 422 for an unknown branch/commit becomes InvalidURL naming the ref."""
    client, _, _ = make_client({f"{REPO_URL}/commits/nope": [StubResponse(422)]})
    with pytest.raises(InvalidURL, match="'nope'"):
        client.get_commit("octo", "demo", "nope")


# --- retries ---------------------------------------------------------------------------------


def test_server_error_is_retried_twice_then_fails() -> None:
    """5xx is retried twice (waiting 1 s, then 2 s) and then becomes GitHubAPIError."""
    client, session, waits = make_client({REPO_URL: [StubResponse(503)]})
    with pytest.raises(GitHubAPIError):
        client.get_repo("octo", "demo")
    assert len(session.requested) == 3
    assert waits == [1, 2]


def test_server_error_then_success_recovers() -> None:
    """One 5xx followed by 200 succeeds after a single retry."""
    client, session, waits = make_client(
        {REPO_URL: [StubResponse(502), StubResponse(200, repo_json())]}
    )
    assert client.get_repo("octo", "demo").default_branch == "main"
    assert waits == [1]


def test_timeouts_are_retried_then_fail() -> None:
    """Three timeouts in a row become GitHubAPIError instead of a crash."""
    client, session, waits = make_client({REPO_URL: [requests.Timeout("slow")]})
    with pytest.raises(GitHubAPIError, match="timeout"):
        client.get_repo("octo", "demo")
    assert len(session.requested) == 3


def test_client_errors_are_not_retried() -> None:
    """A 404 is final: asked once, no waiting."""
    client, session, waits = make_client({})
    with pytest.raises(RepoNotFoundOrPrivate):
        client.get_repo("octo", "demo")
    assert (len(session.requested), waits) == (1, [])


# --- pre-flight and API usage ----------------------------------------------------------------


def test_preflight_stops_when_too_few_calls_left() -> None:
    """With fewer than 5 calls left, the run stops with a warning that explains why."""
    client, _, _ = make_client({RATE_URL: [StubResponse(200, rate_json(3, limit=60))]})
    with pytest.raises(RateLimit) as caught:
        client.check_rate_limit()
    message = caught.value.message
    assert message.startswith("Stopped before starting: only 3 of 60")
    assert "2026-11-30 00:53 UTC" in message
    assert "token" in caught.value.hint
    assert caught.value.to_dict()["severity"] == "warning"


def test_preflight_passes_and_records_usage() -> None:
    """With enough calls left, pre-flight passes; it is free, so it isn't counted as used."""
    client, _, _ = make_client({RATE_URL: [StubResponse(200, rate_json(4999))]}, token="t")
    client.check_rate_limit()
    usage = client.usage()
    assert (usage.calls_used, usage.remaining, usage.limit) == (0, 4999, 5000)
    assert usage.resets_at == "2026-11-30T00:53:20Z"


def test_rate_limit_headers_and_calls_are_counted() -> None:
    """Every REST call is counted and the latest rate-limit headers are kept."""
    headers = {"x-ratelimit-remaining": "41", "x-ratelimit-limit": "60", "x-ratelimit-reset": "1"}
    client, _, _ = make_client({REPO_URL: [StubResponse(200, repo_json(), headers=headers)]})
    client.get_repo("octo", "demo")
    usage = client.usage()
    assert (usage.calls_used, usage.remaining, usage.limit) == (1, 41, 60)


# --- commit, tree, files ---------------------------------------------------------------------


def test_get_commit_returns_sha_date_and_message() -> None:
    """The commit endpoint gives the snapshot's SHA, date and message."""
    body = {"sha": SHA, "commit": {"committer": {"date": "2026-11-28T10:14:00Z"}, "message": "Fix"}}
    client, _, _ = make_client({f"{REPO_URL}/commits/main": [StubResponse(200, body)]})
    commit = client.get_commit("octo", "demo", "main")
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
    client, _, _ = make_client(
        {f"{REPO_URL}/git/trees/{SHA}?recursive=1": [StubResponse(200, body)]}
    )
    tree = client.get_tree("octo", "demo", SHA)
    assert [(e.path, e.type, e.size) for e in tree.entries] == [
        ("src", "tree", None),
        ("requirements.txt", "blob", 42),
    ]
    assert tree.truncated


def test_get_file_text_downloads_by_sha_strips_bom_and_caches() -> None:
    """Files come from raw.githubusercontent.com at the exact SHA, once per run."""
    client, session, _ = make_client(
        {f"{RAW}/requirements.txt": [StubResponse(200, content=b"\xef\xbb\xbfflask\n")]}
    )
    assert client.get_file_text("octo", "demo", SHA, "requirements.txt") == "flask\n"
    assert client.get_file_text("octo", "demo", SHA, "requirements.txt") == "flask\n"
    assert session.requested == [f"{RAW}/requirements.txt"]
    assert client.usage().calls_used == 0  # raw downloads don't use the API allowance


def test_throttled_raw_download_is_retried() -> None:
    """A 429 on a raw download is retried; the second try succeeds."""
    client, _, waits = make_client(
        {f"{RAW}/a.txt": [StubResponse(429), StubResponse(200, content=b"ok")]}
    )
    assert client.get_file_text("octo", "demo", SHA, "a.txt") == "ok"
    assert waits == [1]


def test_download_files_handles_every_outcome() -> None:
    """Size cap → skipped before download; failure → missed; binary → issue; good → text."""
    client, session, _ = make_client(
        {
            f"{RAW}/good.txt": [StubResponse(200, content=b"flask")],
            f"{RAW}/binary.bin": [StubResponse(200, content=b"\xff\xfe\x00")],
            f"{RAW}/throttled.txt": [StubResponse(429)],
        }
    )
    entries = [
        TreeEntry("throttled.txt", "blob", 10),
        TreeEntry("big.txt", "blob", 5000),
        TreeEntry("good.txt", "blob", 5),
        TreeEntry("binary.bin", "blob", 3),
    ]
    result = client.download_files("octo", "demo", SHA, entries, max_bytes=1000)
    assert result.texts == {"good.txt": "flask"}
    assert result.missed == ["throttled.txt"]
    assert [(i.code, i.file) for i in result.issues] == [
        ("FILE_TOO_LARGE", "big.txt"),
        ("NOT_TEXT", "binary.bin"),
        ("DOWNLOAD_FAILED", "throttled.txt"),
    ]
    assert f"{RAW}/big.txt" not in session.requested
