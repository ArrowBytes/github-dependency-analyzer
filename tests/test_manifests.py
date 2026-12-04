"""Tests for choosing, downloading and parsing dependency files, incl. -r / -c includes."""

import pytest

from analyzer.config import AnalysisConfig
from analyzer.discovery import discover
from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.manifests import ParsedFiles, parse_dependency_files, parser_kind
from analyzer.models import Evidence, Issue


class FakeFiles:
    """An in-memory repository: serves file texts and records each download round."""

    def __init__(self, files: dict[str, str], failing: tuple[str, ...] = ()) -> None:
        """files maps path → text; paths in failing can't be downloaded."""
        self.files = files
        self.failing = failing
        self.rounds: list[list[str]] = []

    @property
    def tree(self) -> Tree:
        """The file list, as GitHub would send it."""
        return Tree([TreeEntry(path, "blob", 10) for path in sorted(self.files)], False)

    def download(self, entries: list[TreeEntry]) -> Downloads:
        """Like GitHubClient.download_files, without the network."""
        paths = [entry.path for entry in entries]
        self.rounds.append(paths)
        failed = [path for path in paths if path in self.failing]
        return Downloads(
            texts={path: self.files[path] for path in paths if path not in failed},
            issues=[Issue("DOWNLOAD_FAILED", "warning", path, "", "") for path in failed],
            missed=failed,
        )


def run(files: dict[str, str], failing: tuple[str, ...] = ()) -> tuple[ParsedFiles, FakeFiles]:
    """Discover projects in the fake repo, then parse their dependency files."""
    fake = FakeFiles(files, failing)
    projects, _, _ = discover(fake.tree, AnalysisConfig(), {})
    return parse_dependency_files(projects, fake.tree, fake.download), fake


def names(evidence: list[Evidence]) -> list[tuple[str, str, str]]:
    """(name, file, scope) of each evidence item."""
    return [(item.raw_name, item.file_path, item.scope) for item in evidence]


def codes(issues: list[Issue]) -> list[str]:
    """Issue codes in order."""
    return [issue.code for issue in issues]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("requirements.txt", "requirements"),
        ("api/requirements/dev.txt", "requirements"),
        ("Pipfile", "pipfile"),
        ("svc/Pipfile.lock", "pipfile-lock"),
        ("pyproject.toml", "pyproject"),
        ("poetry.lock", "poetry-lock"),
        ("uv.lock", "uv-lock"),
        ("legacy/setup.py", "setup-py"),
        ("setup.cfg", "setup-cfg"),
        ("environment.yml", None),
        ("package.json", None),  # M5
    ],
)
def test_parser_kind(path: str, kind: str | None) -> None:
    """Each file name maps to its parser (or none yet)."""
    assert parser_kind(path) == kind


def test_each_project_file_is_parsed_with_its_parser() -> None:
    """Every Python manifest and lockfile goes to its parser; Node files are left alone."""
    parsed, fake = run(
        {
            "requirements.txt": "flask\n",
            "pyproject.toml": '[project]\ndependencies = ["click"]\n',
            "svc/Pipfile": '[packages]\nfastapi = "*"\n',
            "svc/Pipfile.lock": '{"default": {"fastapi": {"version": "==0.115.0"}}}',
            "old/setup.py": "setup(install_requires=['six'])\n",
            "old/setup.cfg": "[options]\ntests_require = nose\n",
            "web/package.json": "{}",
        }
    )
    assert names(parsed.evidence) == [
        ("nose", "old/setup.cfg", "test"),
        ("six", "old/setup.py", "runtime"),
        ("click", "pyproject.toml", "runtime"),
        ("flask", "requirements.txt", "runtime"),
        ("fastapi", "svc/Pipfile", "runtime"),
        ("fastapi", "svc/Pipfile.lock", "runtime"),
    ]
    assert fake.rounds == [
        [
            "old/setup.cfg",
            "old/setup.py",
            "pyproject.toml",
            "requirements.txt",
            "svc/Pipfile",
            "svc/Pipfile.lock",
        ]
    ]


def test_pdm_sections_are_collected_as_not_analyzed() -> None:
    """A pyproject.toml with [tool.pdm.dev-dependencies] adds a 'found but not analyzed' entry."""
    parsed, _ = run({"pyproject.toml": '[tool.pdm.dev-dependencies]\ntest = ["pytest"]\n'})
    assert [item.path for item in parsed.not_analyzed] == ["pyproject.toml"]


def test_included_file_is_parsed_once_with_the_includers_project_and_scope() -> None:
    """'-r extra.in' from a dev file: extra.in is read in a second round, as dev."""
    parsed, fake = run(
        {
            "requirements.txt": "flask\n",
            "requirements-dev.txt": "-r requirements.txt\n-r extra.in\npytest\n",
            "extra.in": "black\n",
        }
    )
    assert names(parsed.evidence) == [
        ("black", "extra.in", "dev"),
        ("pytest", "requirements-dev.txt", "dev"),
        ("flask", "requirements.txt", "runtime"),
    ]
    assert fake.rounds == [["requirements-dev.txt", "requirements.txt"], ["extra.in"]]


def test_include_loops_stop() -> None:
    """a.in -r b.in, b.in -r a.in: each is read once and the loop ends."""
    parsed, fake = run(
        {
            "requirements.txt": "-r a.in\n",
            "a.in": "-r b.in\nalpha\n",
            "b.in": "-r a.in\n-r requirements.txt\nbeta\n",
        }
    )
    assert [item.raw_name for item in parsed.evidence] == ["alpha", "beta"]
    assert fake.rounds == [["requirements.txt"], ["a.in"], ["b.in"]]


def test_constraints_files_are_tagged() -> None:
    """'-c' targets give version information only (tag 'constraint'), also a discovered one."""
    parsed, _ = run(
        {
            "requirements.txt": "-c constraints.txt\n-c requirements-pins.txt\nflask\n",
            "constraints.txt": "-r more-pins.in\nurllib3==2.2.3\n",
            "more-pins.in": "idna==3.10\n",
            "requirements-pins.txt": "click==8.1.7\n",
        }
    )
    tagged = {item.raw_name: item.tags for item in parsed.evidence}
    assert tagged == {
        "urllib3": ["constraint"],
        "idna": ["constraint"],
        "click": ["constraint"],
        "flask": [],
    }


def test_includes_that_cannot_be_followed_are_issues() -> None:
    """A missing file, a URL and a path outside the repo each give an issue; the rest is read."""
    parsed, _ = run(
        {
            "requirements.txt": (
                "-r missing.txt\n-r https://example.org/r.txt\n-c ../../x.txt\nflask\n"
            ),
        }
    )
    assert codes(parsed.issues) == ["INCLUDE_NOT_FOUND", "INCLUDE_NOT_FETCHED", "INCLUDE_NOT_FOUND"]
    assert [item.raw_name for item in parsed.evidence] == ["flask"]


def test_failed_downloads_are_reported_and_skipped() -> None:
    """A file that can't be downloaded is listed as missed; its includes aren't followed."""
    parsed, _ = run(
        {"requirements.txt": "-r base.in\n", "base.in": "flask\n"},
        failing=("requirements.txt",),
    )
    assert parsed.missed == ["requirements.txt"]
    assert codes(parsed.issues) == ["DOWNLOAD_FAILED"]
    assert parsed.evidence == []


def test_failed_include_download_is_reported() -> None:
    """An included file that fails to download is missed too."""
    parsed, _ = run(
        {"requirements.txt": "-r base.in\nflask\n", "base.in": "requests\n"},
        failing=("base.in",),
    )
    assert parsed.missed == ["base.in"]
    assert [item.raw_name for item in parsed.evidence] == ["flask"]
