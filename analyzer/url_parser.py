"""Checks a pasted GitHub link and extracts owner, repo and an optional branch/commit (ref)."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from analyzer.errors import InvalidURL

ALLOWED_HOSTS = {"github.com", "www.github.com"}
# GitHub user/org names: letters, digits and hyphens, not starting with a hyphen, max 39 characters.
OWNER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
# Repository names: letters, digits, '.', '_' and '-', max 100 characters.
REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


@dataclass(frozen=True)
class RepoRef:
    """Which repository to analyze, and optionally which branch/tag/commit."""

    owner: str
    repo: str
    ref: str | None = None


def parse_github_url(url: str) -> RepoRef:
    """Validate a GitHub repository URL and return its parts, or raise InvalidURL."""
    url = url.strip()
    if not url:
        raise InvalidURL("Please enter a GitHub repository URL.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise InvalidURL("The URL must start with https:// (or http://).")
    host = parts.netloc.lower()
    if host == "gist.github.com":
        raise InvalidURL(
            "Gists are not repositories.", hint="Paste the link of a repository instead."
        )
    if host not in ALLOWED_HOSTS:
        raise InvalidURL(
            f"'{parts.netloc}' is not github.com. Only GitHub repositories are supported."
        )
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2:
        raise InvalidURL("The URL is missing the owner or the repository name.")
    owner, repo = segments[0], strip_git_suffix(segments[1])
    check_names(owner, repo)
    return RepoRef(owner=owner, repo=repo, ref=ref_from_segments(segments))


def strip_git_suffix(repo: str) -> str:
    """Remove a trailing '.git', as in clone URLs like https://github.com/owner/repo.git."""
    return repo[: -len(".git")] if repo.endswith(".git") else repo


def check_names(owner: str, repo: str) -> None:
    """Raise InvalidURL if owner or repo contains characters GitHub does not allow."""
    if not OWNER_PATTERN.match(owner):
        raise InvalidURL(f"'{owner}' is not a valid GitHub owner name.")
    if not REPO_PATTERN.match(repo) or repo in (".", ".."):
        raise InvalidURL(f"'{repo}' is not a valid GitHub repository name.")


def ref_from_segments(segments: list[str]) -> str | None:
    """Return the ref from '/tree/<ref>' or '/blob/<ref>/<path>' URLs, otherwise None."""
    if len(segments) >= 4 and segments[2] in ("tree", "blob"):
        return segments[3]
    return None
