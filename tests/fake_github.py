"""A stand-in for GitHubClient that serves a mini-repo from a local folder, so tests run offline."""

from pathlib import Path

from analyzer.errors import GitHubAPIError, RepoNotFoundOrPrivate
from analyzer.github_client import CommitInfo, GitHubClient, RepoInfo, Tree, TreeEntry

FIXTURE_REPOS = Path(__file__).parent / "fixtures" / "repos"
FAKE_SHA = "abc1234def5678abc1234def5678abc1234def56"
FAKE_COMMIT_DATE = "2026-11-28T10:14:00Z"


class FakeGitHubClient(GitHubClient):
    """Same methods as GitHubClient, but answers from repo_dir instead of the network."""

    def __init__(
        self,
        repo_dir: Path,
        owner: str = "octo",
        repo: str = "demo",
        default_branch: str = "main",
        private: bool = False,
    ) -> None:
        """Remember the folder to serve. Deliberately skips GitHubClient.__init__ (no network)."""
        self.repo_dir = repo_dir
        self.owner = owner
        self.repo = repo
        self.default_branch = default_branch
        self.private = private
        self.has_token = True
        self.requested_refs: list[str] = []
        self.downloaded: list[str] = []

    def get_repo(self, owner: str, repo: str) -> RepoInfo:
        """Answer like GitHub: unknown names → not found; private → rejected."""
        if (owner.lower(), repo.lower()) != (self.owner.lower(), self.repo.lower()):
            raise RepoNotFoundOrPrivate("The repository was not found, or it is private.")
        if self.private:
            raise RepoNotFoundOrPrivate(f"Repository {owner}/{repo} is private.")
        return RepoInfo(self.owner, self.repo, self.default_branch, archived=False, fork=False)

    def get_commit(self, owner: str, repo: str, ref: str) -> CommitInfo:
        """Always return the same fake commit, and remember which ref was asked for."""
        self.requested_refs.append(ref)
        return CommitInfo(sha=FAKE_SHA, date=FAKE_COMMIT_DATE, message="Fake commit")

    def get_tree(self, owner: str, repo: str, sha: str) -> Tree:
        """List every file under repo_dir, with paths written like GitHub's ('a/b.txt')."""
        files = sorted(path for path in self.repo_dir.rglob("*") if path.is_file())
        entries = [
            TreeEntry(path.relative_to(self.repo_dir).as_posix(), "blob", path.stat().st_size)
            for path in files
        ]
        return Tree(entries=entries, truncated=False)

    def get_file_text(self, owner: str, repo: str, sha: str, path: str) -> str:
        """Read one file from repo_dir, and remember that it was downloaded."""
        full_path = self.repo_dir / path
        if not full_path.is_file():
            raise GitHubAPIError(f"Could not download {path} (HTTP 404).")
        self.downloaded.append(path)
        return full_path.read_bytes().decode("utf-8-sig")
