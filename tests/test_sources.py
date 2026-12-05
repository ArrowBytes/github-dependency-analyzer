"""Tests for downloading and scanning the selected source files (analyzer/sources.py)."""

from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Issue, Project
from analyzer.sources import scan_sources, scanner_for


class FakeDownloads:
    """Serves file texts; paths in failing can't be downloaded. Records each request."""

    def __init__(self, files: dict[str, str], failing: tuple[str, ...] = ()) -> None:
        """files maps path → text."""
        self.files = files
        self.failing = failing
        self.requests: list[list[str]] = []

    @property
    def tree(self) -> Tree:
        """The file list."""
        return Tree([TreeEntry(path, "blob", 10) for path in sorted(self.files)], False)

    def download(self, entries: list[TreeEntry]) -> Downloads:
        """Like GitHubClient.download_files, without the network."""
        paths = [entry.path for entry in entries]
        self.requests.append(paths)
        failed = [path for path in paths if path in self.failing]
        issues = [Issue("DOWNLOAD_FAILED", "warning", path, "failed", "") for path in failed]
        texts = {path: self.files[path] for path in paths if path not in failed}
        return Downloads(texts=texts, issues=issues, missed=failed)


def project(project_id: str, sources: list[str], tests: list[str] = ()) -> Project:
    """A project with selected source files."""
    ecosystem, path = project_id.split(":")
    return Project(
        id=project_id,
        path=path,
        ecosystem=ecosystem,
        source_files=sources,
        test_files=list(tests),
    )


def test_scanner_for_picks_by_extension() -> None:
    """Python files and notebooks have a scanner; JavaScript gets one in M7b."""
    assert scanner_for("a/b.py") is not None
    assert scanner_for("NB.IPYNB") is not None
    assert scanner_for("web/index.ts") is None


def test_sources_are_downloaded_once_and_scanned() -> None:
    """One download round, sorted; test files tagged; JS files counted, not fetched."""
    fake = FakeDownloads(
        {
            "api/main.py": "import flask\n",
            "api/tests/test_main.py": "import pytest\n",
            "web/index.js": "require('x')\n",
        }
    )
    projects = [
        project(
            "python:api", ["api/main.py", "api/tests/test_main.py"], ["api/tests/test_main.py"]
        ),
        project("node:web", ["web/index.js"]),
    ]
    result = scan_sources(projects, fake.tree, fake.download)
    assert fake.requests == [["api/main.py", "api/tests/test_main.py"]]
    found = [(item.raw_name, item.project_id, item.scope) for item in result.evidence]
    assert found == [("flask", "python:api", ""), ("pytest", "python:api", "test")]
    assert (result.scanned_projects, result.unscanned_files) == ({"python:api"}, 1)


def test_failed_downloads_and_issues_are_passed_on() -> None:
    """A failed file is missed (the run becomes INCOMPLETE); scanner issues are collected."""
    fake = FakeDownloads(
        {"a/ok.py": "import x\nimportlib.import_module(n)\n", "a/gone.py": "import y\n"},
        failing=("a/gone.py",),
    )
    result = scan_sources([project("python:a", ["a/gone.py", "a/ok.py"])], fake.tree, fake.download)
    assert result.missed == ["a/gone.py"]
    assert [issue.code for issue in result.issues] == ["DOWNLOAD_FAILED", "DYNAMIC_IMPORT_UNKNOWN"]
    assert result.unknown_dynamic == 1


def test_no_scannable_files_means_no_download() -> None:
    """Nothing selected (or only JS): no request at all, no project counted as scanned."""
    fake = FakeDownloads({"web/a.ts": ""})
    result = scan_sources([project("node:web", ["web/a.ts"])], fake.tree, fake.download)
    assert (fake.requests, result.scanned_projects) == ([], set())
