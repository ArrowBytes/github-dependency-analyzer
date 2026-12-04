"""End-to-end tests of analyze() with the offline FakeGitHubClient."""

from pathlib import Path

import pytest
from fake_github import FAKE_SHA, FIXTURE_REPOS, FakeGitHubClient

from analyzer.errors import InvalidURL, RepoNotFoundOrPrivate
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"


@pytest.fixture
def fake() -> FakeGitHubClient:
    """A fake GitHub serving the python_basic mini-repo as octo/demo."""
    return FakeGitHubClient(FIXTURE_REPOS / "python_basic")


def test_snapshot_pins_the_commit(fake: FakeGitHubClient) -> None:
    """The snapshot records the default branch and the exact commit SHA."""
    snapshot = analyze(URL, fake).snapshot
    assert (snapshot.owner, snapshot.repo, snapshot.branch) == ("octo", "demo", "main")
    assert snapshot.sha == FAKE_SHA
    assert snapshot.stamp().startswith(
        "Analysis of octo/demo @ main, commit abc1234 (committed 2026-11-28 10:14 UTC), analyzed "
    )


def test_root_requirements_become_dependencies(fake: FakeGitHubClient) -> None:
    """Every valid line of the root requirements.txt becomes a normalized dependency."""
    result = analyze(URL, fake)
    summary = [(d.name, d.version_certainty) for d in result.dependencies]
    assert summary == [
        ("flask", "exact"),
        ("python-dotenv", "unbounded"),
        ("pyyaml", "constrained"),
        ("requests", "constrained"),
    ]
    assert [p.id for p in result.projects] == ["python:."]


def test_evidence_links_point_to_the_exact_line_at_the_sha(fake: FakeGitHubClient) -> None:
    """Each evidence item links to its line in GitHub at the pinned commit."""
    flask = analyze(URL, fake).dependencies[0]
    assert flask.evidence[0].file_url == (
        f"https://github.com/octo/demo/blob/{FAKE_SHA}/requirements.txt#L2"
    )


def test_bad_lines_are_issues_not_errors(fake: FakeGitHubClient) -> None:
    """The '-r' line and the invalid line are reported as issues; the run still succeeds."""
    codes = [issue.code for issue in analyze(URL, fake).issues]
    assert codes == ["UNSUPPORTED_LINE", "MALFORMED_LINE"]


def test_only_the_needed_file_is_downloaded(fake: FakeGitHubClient) -> None:
    """Remote-only rule: just requirements.txt is fetched, nothing else in the repo."""
    analyze(URL, fake)
    assert fake.downloaded == ["requirements.txt"]


def test_ref_in_url_is_used_instead_of_default_branch(fake: FakeGitHubClient) -> None:
    """A /tree/<ref> URL analyzes that ref."""
    snapshot = analyze("https://github.com/octo/demo/tree/release-1", fake).snapshot
    assert fake.requested_refs == ["release-1"]
    assert snapshot.branch == "release-1"


def test_repo_without_requirements_gives_info_issue(tmp_path: Path) -> None:
    """No root requirements.txt → empty inventory plus an explanatory issue, not an error."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    result = analyze(URL, FakeGitHubClient(tmp_path))
    assert result.dependencies == []
    assert [issue.code for issue in result.issues] == ["NO_ROOT_REQUIREMENTS"]


def test_non_utf8_requirements_is_an_issue(tmp_path: Path) -> None:
    """A requirements.txt that is not UTF-8 text is skipped with an issue."""
    (tmp_path / "requirements.txt").write_bytes(b"\xff\xfe\x00bad")
    result = analyze(URL, FakeGitHubClient(tmp_path))
    assert result.dependencies == []
    assert result.issues[0].code == "FILE_UNREADABLE"


def test_invalid_url_is_rejected_before_any_github_call(fake: FakeGitHubClient) -> None:
    """A bad URL fails fast with InvalidURL and GitHub is never asked."""
    with pytest.raises(InvalidURL):
        analyze("https://gitlab.com/octo/demo", fake)
    assert fake.requested_refs == []


def test_unknown_repo_raises_not_found(fake: FakeGitHubClient) -> None:
    """A repo GitHub doesn't know raises RepoNotFoundOrPrivate."""
    with pytest.raises(RepoNotFoundOrPrivate):
        analyze("https://github.com/octo/missing", fake)


def test_private_repo_raises_not_found_or_private() -> None:
    """A private repo is refused."""
    fake = FakeGitHubClient(FIXTURE_REPOS / "python_basic", private=True)
    with pytest.raises(RepoNotFoundOrPrivate, match="private"):
        analyze(URL, fake)
