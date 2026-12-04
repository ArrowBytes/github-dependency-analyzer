"""The only module that talks to GitHub: repo check, snapshot commit, file tree, raw files."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote

import requests
from dotenv import load_dotenv

from analyzer.errors import GitHubAPIError, RepoNotFoundOrPrivate

API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"
TIMEOUT_SECONDS = 15
USER_AGENT = "dependency-analyzer"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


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


class GitHubClient:
    """Talks to the GitHub REST API and raw.githubusercontent.com through one requests.Session."""

    def __init__(self, token: str | None = None, session: requests.Session | None = None) -> None:
        """Set up headers. The token is only placed in the Authorization header, never stored."""
        self.session = session if session is not None else requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.session.headers["Accept"] = "application/vnd.github+json"
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self.has_token = bool(token)

    @classmethod
    def from_env(cls) -> Self:
        """Create a client using GITHUB_TOKEN from the project's .env file (none if missing)."""
        load_dotenv(ENV_FILE)
        return cls(token=os.getenv("GITHUB_TOKEN") or None)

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
        data = self._get_json(f"/repos/{owner}/{repo}/commits/{quote(ref)}")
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
        """Download one file at the given commit and decode it as UTF-8 text."""
        response = self._get(f"{RAW_ROOT}/{owner}/{repo}/{sha}/{quote(path)}")
        if response.status_code != 200:
            raise GitHubAPIError(f"Could not download {path} (HTTP {response.status_code}).")
        return response.content.decode("utf-8-sig")

    def _get_json(self, api_path: str) -> dict[str, Any]:
        """GET a REST API path and return its JSON body, or raise a fatal error."""
        response = self._get(API_ROOT + api_path)
        if response.status_code == 404:
            raise RepoNotFoundOrPrivate("The repository was not found, or it is private.")
        if response.status_code != 200:
            raise GitHubAPIError(f"GitHub returned HTTP {response.status_code}.")
        return response.json()

    def _get(self, url: str) -> requests.Response:
        """Send one GET request; turn network problems (timeout, offline) into GitHubAPIError."""
        try:
            return self.session.get(url, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as error:
            raise GitHubAPIError(f"Could not reach GitHub ({type(error).__name__}).") from error
