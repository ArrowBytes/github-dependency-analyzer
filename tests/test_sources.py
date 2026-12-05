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
    """Python files, notebooks and every JavaScript/TypeScript kind have a scanner."""
    for path in ("a/b.py", "NB.IPYNB", "web/index.ts", "x.tsx", "y.mjs", "z.cjs", "w.jsx"):
        assert scanner_for(path) is not None
    assert scanner_for("styles.css") is None


def test_sources_are_downloaded_once_and_scanned() -> None:
    """tsconfig first, then one round of sources, sorted; test files tagged; the project's
    alias ('@app/…') is not taken for a package."""
    fake = FakeDownloads(
        {
            "api/main.py": "import flask\n",
            "api/tests/test_main.py": "import pytest\n",
            "web/index.js": "require('x');\nimport home from '@app/home';\n",
            "web/tsconfig.json": '{"compilerOptions": {"paths": {"@app/*": ["src/*"]}}}',
        }
    )
    projects = [
        project(
            "python:api", ["api/main.py", "api/tests/test_main.py"], ["api/tests/test_main.py"]
        ),
        project("node:web", ["web/index.js"]),
    ]
    result = scan_sources(projects, fake.tree, fake.download)
    assert fake.requests == [
        ["web/tsconfig.json"],
        ["api/main.py", "api/tests/test_main.py", "web/index.js"],
    ]
    found = [(item.raw_name, item.project_id, item.scope) for item in result.evidence]
    assert found == [
        ("flask", "python:api", ""),
        ("pytest", "python:api", "test"),
        ("x", "node:web", ""),
    ]
    assert result.scanned_projects == {"python:api", "node:web"}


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


def test_no_source_files_means_no_download() -> None:
    """Nothing selected (a file without a scanner is ignored): no request, nothing scanned."""
    fake = FakeDownloads({"web/a.css": "", "web/tsconfig.json": "{}"})
    result = scan_sources([project("node:web", ["web/a.css"])], fake.tree, fake.download)
    assert fake.requests == [["web/tsconfig.json"]]
    assert (result.evidence, result.scanned_projects) == ([], set())
