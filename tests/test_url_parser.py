"""Tests for the GitHub URL parser: a table of good URLs and a table of bad ones."""

import pytest

from analyzer.errors import InvalidURL
from analyzer.url_parser import RepoRef, parse_github_url

VALID_URLS = [
    ("https://github.com/pallets/flask", RepoRef("pallets", "flask")),
    ("http://github.com/pallets/flask", RepoRef("pallets", "flask")),
    ("https://www.github.com/pallets/flask", RepoRef("pallets", "flask")),
    ("https://github.com/pallets/flask/", RepoRef("pallets", "flask")),
    ("https://github.com/pallets/flask.git", RepoRef("pallets", "flask")),
    ("  https://github.com/pallets/flask  ", RepoRef("pallets", "flask")),
    ("HTTPS://GitHub.com/pallets/flask", RepoRef("pallets", "flask")),
    ("https://github.com/pallets/flask/tree/3.0.x", RepoRef("pallets", "flask", "3.0.x")),
    ("https://github.com/psf/requests/blob/main/setup.py", RepoRef("psf", "requests", "main")),
    ("https://github.com/pallets/flask/tree", RepoRef("pallets", "flask")),
    ("https://github.com/pallets/flask/issues/123", RepoRef("pallets", "flask")),
    ("https://github.com/pallets/flask?tab=readme", RepoRef("pallets", "flask")),
    ("https://github.com/my-org/my_repo.v2", RepoRef("my-org", "my_repo.v2")),
]

INVALID_URLS = [
    "",
    "   ",
    "github.com/pallets/flask",
    "ftp://github.com/pallets/flask",
    "https://gitlab.com/pallets/flask",
    "https://github.com.evil.com/pallets/flask",
    "https://gist.github.com/someone/abc123",
    "https://github.com/",
    "https://github.com/pallets",
    "https://github.com/-bad-owner/repo",
    "https://github.com/owner/bad%20name",
    "https://github.com/owner/..",
    "not a url at all",
]


@pytest.mark.parametrize(("url", "expected"), VALID_URLS)
def test_valid_urls_are_parsed(url: str, expected: RepoRef) -> None:
    """Each valid URL gives the expected owner, repo and ref."""
    assert parse_github_url(url) == expected


@pytest.mark.parametrize("url", INVALID_URLS)
def test_invalid_urls_raise_invalid_url(url: str) -> None:
    """Each invalid URL raises InvalidURL with a message and a hint."""
    with pytest.raises(InvalidURL) as caught:
        parse_github_url(url)
    assert caught.value.message
    assert caught.value.hint
    assert caught.value.http_status == 400
