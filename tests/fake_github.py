"""A stand-in for GitHubClient that serves a mini-repo from a local folder, so tests run offline."""

from pathlib import Path

from analyzer.errors import EmptyRepo, GitHubAPIError, RepoNotFoundOrPrivate
from analyzer.github_client import (
    CommitInfo,
    GitHubClient,
    RepoInfo,
    Tree,
    TreeEntry,
    ensure_enough_calls,
)

FIXTURE_REPOS = Path(__file__).parent / "fixtures" / "repos"
FAKE_SHA = "abc1234def5678abc1234def5678abc1234def56"
FAKE_COMMIT_DATE = "2026-11-28T10:14:00Z"
FAKE_RESET_EPOCH = 1_796_000_000  # some fixed future time, so test output is predictable


class FakeGitHubClient(GitHubClient):
    """Same methods as GitHubClient, but answers from repo_dir instead of the network.

    The keyword options switch on GitHub's problem cases (empty repo, truncated tree, ...).
    download_files() is inherited unchanged, so the real size checks and thread pool are tested.
    """

    def __init__(
        self,
        repo_dir: Path,
        owner: str = "octo",
        repo: str = "demo",
        default_branch: str = "main",
        *,
        private: bool = False,
        empty: bool = False,
        truncated: bool = False,
        calls_left: int = 5000,
        has_token: bool = True,
        failing_files: tuple[str, ...] = (),
    ) -> None:
        """Remember the folder and options. Skips GitHubClient.__init__ on purpose (no network)."""
        self.repo_dir = repo_dir
        self.owner = owner
        self.repo = repo
        self.default_branch = default_branch
        self.private = private
        self.empty = empty
        self.truncated = truncated
        self.failing_files = failing_files
        self.has_token = has_token
        self.api_calls_used = 0
        self.rate_remaining = calls_left
        self.rate_limit = 5000 if has_token else 60
        self.rate_reset = FAKE_RESET_EPOCH
        self.calls: list[str] = []
        self.requested_refs: list[str] = []
        self.downloaded: list[str] = []

    def check_rate_limit(self) -> None:
        """Apply the real pre-flight rule to the fake's 'calls left' number."""
        self.calls.append("rate_limit")
        ensure_enough_calls(self.rate_remaining, self.rate_limit, self.rate_reset, self.has_token)

    def get_repo(self, owner: str, repo: str) -> RepoInfo:
        """Answer like GitHub: unknown names → not found; private → rejected."""
        self._count("repo")
        if (owner.lower(), repo.lower()) != (self.owner.lower(), self.repo.lower()):
            raise RepoNotFoundOrPrivate("The repository was not found, or it is private.")
        if self.private:
            raise RepoNotFoundOrPrivate(f"Repository {owner}/{repo} is private.")
        return RepoInfo(self.owner, self.repo, self.default_branch, archived=False, fork=False)

    def get_commit(self, owner: str, repo: str, ref: str) -> CommitInfo:
        """Return the same fake commit every time (or EmptyRepo), remembering the ref asked for."""
        self._count("commit")
        self.requested_refs.append(ref)
        if self.empty:
            raise EmptyRepo("The repository is empty (it has no commits yet).")
        return CommitInfo(sha=FAKE_SHA, date=FAKE_COMMIT_DATE, message="Fake commit")

    def get_tree(self, owner: str, repo: str, sha: str) -> Tree:
        """List every file under repo_dir, with paths written like GitHub's ('a/b.txt')."""
        self._count("tree")
        files = sorted(path for path in self.repo_dir.rglob("*") if path.is_file())
        entries = [
            TreeEntry(path.relative_to(self.repo_dir).as_posix(), "blob", path.stat().st_size)
            for path in files
        ]
        return Tree(entries=entries, truncated=self.truncated)

    def get_file_text(self, owner: str, repo: str, sha: str, path: str) -> str:
        """Read one file from repo_dir (or fail if listed in failing_files)."""
        full_path = self.repo_dir / path
        if path in self.failing_files or not full_path.is_file():
            raise GitHubAPIError(f"Could not download {path} (HTTP 429).")
        self.downloaded.append(path)
        return full_path.read_bytes().decode("utf-8-sig")

    def _count(self, call: str) -> None:
        """Record one REST API call, like the real client's counter."""
        self.calls.append(call)
        self.api_calls_used += 1
