"""The only module that talks to GitHub: repo check, snapshot commit, file tree, raw files."""

import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import quote

import requests
from dotenv import load_dotenv

from analyzer.config import ENV_FILE
from analyzer.errors import (
    AccessBlocked,
    EmptyRepo,
    GitHubAPIError,
    InvalidURL,
    RateLimit,
    RepoNotFoundOrPrivate,
)
from analyzer.models import ApiUsage, Issue, epoch_to_iso, format_utc

API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"
TIMEOUT_SECONDS = 15
USER_AGENT = "dependency-analyzer"
MAX_RETRIES = 2
BACKOFF_SECONDS = (1, 2)  # wait before the 1st and the 2nd retry
SERVER_ERRORS = frozenset({500, 502, 503, 504})
RAW_RETRY_STATUSES = SERVER_ERRORS | {403, 429}  # raw downloads also retry when throttled
MIN_CALLS_LEFT = 5  # pre-flight: a run needs about 3-5 REST API calls
PARALLEL_DOWNLOADS = 8


@dataclass
class RepoInfo:
    """Basic facts about a repository (after following any rename)."""

    owner: str
    repo: str
    default_branch: str
    archived: bool
    fork: bool


@dataclass
class CommitInfo:
    """One commit: its permanent SHA, when it was committed, and its message."""

    sha: str
    date: str
    message: str


@dataclass
class TreeEntry:
    """One path in the repository's file list. type is 'blob' (file) or 'tree' (folder)."""

    path: str
    type: str
    size: int | None


@dataclass
class Tree:
    """The whole file list of one commit. truncated=True means GitHub cut the list short."""

    entries: list[TreeEntry]
    truncated: bool


@dataclass
class Downloads:
    """Result of download_files: the texts we got, issues found, and files we failed to get."""

    texts: dict[str, str]
    issues: list[Issue]
    missed: list[str]


class GitHubClient:
    """Talks to the GitHub REST API and raw.githubusercontent.com through one requests.Session."""

    def __init__(
        self,
        token: str | None = None,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Set up headers and counters. The token only goes into the Authorization header."""
        self.session = session if session is not None else requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.session.headers["Accept"] = "application/vnd.github+json"
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self.has_token = bool(token)
        self.sleep = sleep
        self.api_calls_used = 0
        self.rate_remaining: int | None = None
        self.rate_limit: int | None = None
        self.rate_reset: int | None = None
        self.cache: dict[tuple[str, str, str, str], str] = {}

    @classmethod
    def from_env(cls) -> Self:
        """Create a client using GITHUB_TOKEN from the project's .env file (none if missing)."""
        load_dotenv(ENV_FILE)
        return cls(token=os.getenv("GITHUB_TOKEN") or None)

    def check_rate_limit(self) -> None:
        """Pre-flight: ask GitHub (free call) how many API calls are left; stop early if too few."""
        core = self._get_json("/rate_limit")["resources"]["core"]
        self.rate_remaining, self.rate_limit = core["remaining"], core["limit"]
        self.rate_reset = core["reset"]
        ensure_enough_calls(core["remaining"], core["limit"], core["reset"], self.has_token)

    def get_repo(self, owner: str, repo: str) -> RepoInfo:
        """Check the repository exists and is public; return its default branch and flags."""
        data = self._get_json(f"/repos/{owner}/{repo}")
        if data.get("private"):
            raise RepoNotFoundOrPrivate(f"Repository {owner}/{repo} is private.")
        return RepoInfo(
            owner=data["owner"]["login"],
            repo=data["name"],
            default_branch=data["default_branch"],
            archived=bool(data.get("archived")),
            fork=bool(data.get("fork")),
        )

    def get_commit(self, owner: str, repo: str, ref: str) -> CommitInfo:
        """Pin a branch/tag/SHA to one exact commit: its SHA, commit date and message."""
        response = self._api_get(f"/repos/{owner}/{repo}/commits/{quote(ref)}")
        if response.status_code == 422:
            raise InvalidURL(
                f"Branch or commit '{ref}' was not found in {owner}/{repo}.",
                hint="Check the branch name in the URL, or paste the plain repository link.",
            )
        check_api_status(response)
        data = response.json()
        return CommitInfo(
            sha=data["sha"],
            date=data["commit"]["committer"]["date"],
            message=data["commit"]["message"],
        )

    def get_tree(self, owner: str, repo: str, sha: str) -> Tree:
        """Get the list of every file path (with sizes) in the given commit."""
        data = self._get_json(f"/repos/{owner}/{repo}/git/trees/{sha}?recursive=1")
        entries = [
            TreeEntry(path=item["path"], type=item["type"], size=item.get("size"))
            for item in data.get("tree", [])
        ]
        return Tree(entries=entries, truncated=bool(data.get("truncated")))

    def get_file_text(self, owner: str, repo: str, sha: str, path: str) -> str:
        """Download one file at the commit (retrying if throttled) and decode it as UTF-8 text."""
        key = (owner, repo, sha, path)
        if key in self.cache:
            return self.cache[key]
        response = self._get(f"{RAW_ROOT}/{owner}/{repo}/{sha}/{quote(path)}", RAW_RETRY_STATUSES)
        if response.status_code != 200:
            raise GitHubAPIError(f"Could not download {path} (HTTP {response.status_code}).")
        text = response.content.decode("utf-8-sig")
        self.cache[key] = text
        return text

    def download_files(
        self, owner: str, repo: str, sha: str, entries: list[TreeEntry], max_bytes: int
    ) -> Downloads:
        """Download files in parallel after checking their size; problems become issues."""
        result = Downloads(texts={}, issues=[], missed=[])
        wanted: list[str] = []
        for entry in sorted(entries, key=lambda item: item.path):
            if entry.size is not None and entry.size > max_bytes:
                result.issues.append(too_large_issue(entry, max_bytes))
            else:
                wanted.append(entry.path)
        with ThreadPoolExecutor(max_workers=PARALLEL_DOWNLOADS) as pool:
            outcomes = list(
                pool.map(lambda path: self._text_or_error(owner, repo, sha, path), wanted)
            )
        for path, outcome in zip(wanted, outcomes, strict=True):
            if isinstance(outcome, UnicodeDecodeError):
                result.issues.append(not_text_issue(path))
            elif isinstance(outcome, GitHubAPIError):
                result.issues.append(download_failed_issue(path, outcome))
                result.missed.append(path)
            else:
                result.texts[path] = outcome
        return result

    def usage(self) -> ApiUsage:
        """How many API calls this run used, and what GitHub says is left."""
        return ApiUsage(
            has_token=self.has_token,
            calls_used=self.api_calls_used,
            remaining=self.rate_remaining,
            limit=self.rate_limit,
            resets_at=epoch_to_iso(self.rate_reset) if self.rate_reset is not None else None,
        )

    def _text_or_error(
        self, owner: str, repo: str, sha: str, path: str
    ) -> str | GitHubAPIError | UnicodeDecodeError:
        """Download one file; return the error instead of raising it (for the thread pool)."""
        try:
            return self.get_file_text(owner, repo, sha, path)
        except (GitHubAPIError, UnicodeDecodeError) as error:
            return error

    def _get_json(self, api_path: str) -> dict[str, Any]:
        """GET a REST API path and return its JSON body, or raise the matching fatal error."""
        response = self._api_get(api_path)
        check_api_status(response)
        return response.json()

    def _api_get(self, api_path: str) -> requests.Response:
        """GET a REST API path (retrying server errors), counting the call and its rate limit."""
        response = self._get(API_ROOT + api_path, SERVER_ERRORS)
        if api_path != "/rate_limit":  # GitHub does not count this call
            self.api_calls_used += 1
        self._remember_rate_limit(response)
        return response

    def _remember_rate_limit(self, response: requests.Response) -> None:
        """Keep the latest 'calls left / limit / reset time' that GitHub sends in its headers."""
        remaining = header_int(response, "x-ratelimit-remaining")
        if remaining is not None:
            self.rate_remaining = remaining
            self.rate_limit = header_int(response, "x-ratelimit-limit")
            self.rate_reset = header_int(response, "x-ratelimit-reset")

    def _get(self, url: str, retry_statuses: frozenset[int]) -> requests.Response:
        """GET url; on a network error or a status in retry_statuses, wait and retry (max twice)."""
        for attempt in range(MAX_RETRIES + 1):
            response = self._try_get(url)
            last_attempt = attempt == MAX_RETRIES
            if response is not None and (
                response.status_code not in retry_statuses or last_attempt
            ):
                return response
            if last_attempt:
                raise GitHubAPIError("Could not reach GitHub (timeout or no connection).")
            self.sleep(BACKOFF_SECONDS[attempt])
        raise AssertionError("unreachable: the loop always returns or raises")

    def _try_get(self, url: str) -> requests.Response | None:
        """Send one GET request; None means a network problem (timeout, no connection)."""
        try:
            return self.session.get(url, timeout=TIMEOUT_SECONDS)
        except requests.RequestException:
            return None


def check_api_status(response: requests.Response) -> None:
    """Raise the matching fatal error for a REST API response that is not 200 OK."""
    status = response.status_code
    if status == 200:
        return
    if status == 404:
        raise RepoNotFoundOrPrivate("The repository was not found, or it is private.")
    if status == 409:
        raise EmptyRepo("The repository is empty (it has no commits yet).")
    if status in (403, 429) and is_rate_limited(response):
        raise rate_limit_error(response)
    if status in (403, 451):
        raise AccessBlocked(f"GitHub refused access to this repository (HTTP {status}).")
    raise GitHubAPIError(f"GitHub returned HTTP {status}.")


def is_rate_limited(response: requests.Response) -> bool:
    """True if GitHub's headers say the limit is used up or ask us to wait (Retry-After)."""
    return (
        header_int(response, "x-ratelimit-remaining") == 0
        or header_int(response, "retry-after") is not None
    )


def rate_limit_error(response: requests.Response) -> RateLimit:
    """Build a RateLimit error that says when the limit resets (if GitHub told us)."""
    reset = header_int(response, "x-ratelimit-reset")
    retry_after = header_int(response, "retry-after")
    if reset is not None:
        when = f"The limit resets at {format_utc(epoch_to_iso(reset))}."
    elif retry_after is not None:
        when = f"GitHub asks to wait {retry_after} seconds."
    else:
        when = "Try again in a few minutes."
    return RateLimit(f"GitHub's API rate limit was reached. {when}")


def ensure_enough_calls(remaining: int, limit: int, reset_epoch: int, has_token: bool) -> None:
    """Pre-flight rule: raise RateLimit (a warning) if fewer than MIN_CALLS_LEFT are left."""
    if remaining >= MIN_CALLS_LEFT:
        return
    hint = (
        "Wait until the reset time and try again."
        if has_token
        else "Wait until the reset time, or add a GitHub token to .env to get 5,000 calls per hour."
    )
    raise RateLimit(
        f"Stopped before starting: only {remaining} of {limit} GitHub API calls are left this "
        f"hour, and a run needs about {MIN_CALLS_LEFT}. The limit resets at "
        f"{format_utc(epoch_to_iso(reset_epoch))}.",
        hint=hint,
    )


def header_int(response: requests.Response, name: str) -> int | None:
    """Read a whole-number header (e.g. 'x-ratelimit-remaining'); None if missing or bad."""
    try:
        return int(response.headers.get(name))
    except (TypeError, ValueError):
        return None


def too_large_issue(entry: TreeEntry, max_bytes: int) -> Issue:
    """Issue for a file skipped because the tree says it is bigger than the size cap."""
    return Issue(
        code="FILE_TOO_LARGE",
        severity="warning",
        file=entry.path,
        message=f"{entry.path} is {entry.size:,} bytes (limit {max_bytes:,}), so it was skipped.",
        hint="Raise the size limit in the config if you want this file analyzed.",
    )


def not_text_issue(path: str) -> Issue:
    """Issue for a file that is binary or not UTF-8 text."""
    return Issue(
        code="NOT_TEXT",
        severity="warning",
        file=path,
        message=f"{path} is not UTF-8 text, so it was skipped.",
        hint="Save the file as UTF-8 text.",
    )


def download_failed_issue(path: str, error: GitHubAPIError) -> Issue:
    """Issue for a file that could not be downloaded even after retries."""
    return Issue(
        code="DOWNLOAD_FAILED",
        severity="warning",
        file=path,
        message=f"{error.message} The results are incomplete.",
        hint="GitHub may be throttling downloads. Try again in a few minutes.",
    )
