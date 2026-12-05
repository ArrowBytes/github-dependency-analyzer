"""Tests for choosing, downloading and parsing dependency files, incl. -r / -c includes."""

import pytest

from analyzer.config import AnalysisConfig
from analyzer.discovery import discover
from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.manifests import ParsedFiles, initial_jobs, parse_dependency_files, parser_kind
from analyzer.models import Evidence, Issue, Project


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
        ("web/package.json", "package-json"),
        ("package-lock.json", "npm-lock"),
        ("npm-shrinkwrap.json", "npm-lock"),
        ("yarn.lock", "yarn-lock"),
        ("tools/pnpm-lock.yaml", "pnpm-lock"),
        ("bun.lock", None),
        ("Dockerfile", "dockerfile"),
        ("api/Dockerfile.prod", "dockerfile"),
        ("deploy/web.dockerfile", "dockerfile"),
        ("docker-compose.yml", "compose"),
        ("deploy/compose.prod.yaml", "compose"),
        ("dockerfile-notes.txt", None),
    ],
)
def test_parser_kind(path: str, kind: str | None) -> None:
    """Each file name maps to its parser (or none yet)."""
    assert parser_kind(path) == kind


def test_each_project_file_is_parsed_with_its_parser() -> None:
    """Every manifest and lockfile goes to its parser (an empty package.json gives nothing)."""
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
            "web/package.json",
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


# --- Node files (M5a) -------------------------------------------------------------------------

WORKSPACE_REPO = {
    "package.json": '{"workspaces": ["packages/*"], "devDependencies": {"jest": "^29.0.0"}}',
    "package-lock.json": (
        '{"lockfileVersion": 3, "packages": {'
        '"": {"devDependencies": {"jest": "^29.0.0"}},'
        '"node_modules/jest": {"version": "29.7.0", "dev": true},'
        '"node_modules/react": {"version": "18.3.1"},'
        '"node_modules/web": {"link": true, "resolved": "packages/web"},'
        '"packages/web": {"dependencies": {"react": "^18.0.0"}}}}'
    ),
    "packages/web/package.json": '{"name": "web", "engines": {"node": ">=20"},'
    ' "dependencies": {"react": "^18.0.0"}}',
}


def run_with_workspaces(
    files: dict[str, str], prefetched: dict[str, str | None] | None = None
) -> tuple[ParsedFiles, FakeFiles, list]:
    """Like run(), but discovery sees the files' texts, so Node workspaces are found."""
    fake = FakeFiles(files)
    projects, _, _ = discover(fake.tree, AnalysisConfig(), files)
    parsed = parse_dependency_files(projects, fake.tree, fake.download, prefetched)
    return parsed, fake, projects


def test_shared_lockfile_is_downloaded_once_and_parsed_per_member() -> None:
    """The root lockfile serves the root and packages/web: one download, two parses."""
    parsed, fake, _ = run_with_workspaces(WORKSPACE_REPO)
    assert fake.rounds == [["package-lock.json", "package.json", "packages/web/package.json"]]
    locks = [(e.project_id, e.raw_name) for e in parsed.evidence if e.kind == "resolved"]
    assert locks == [
        ("node:.", "jest"),
        ("node:.", "react"),
        ("node:.", "web"),
        ("node:packages/web", "jest"),
        ("node:packages/web", "react"),
    ]


def test_prefetched_files_are_not_downloaded_again() -> None:
    """package.json texts from discovery are reused; a failed one (None) is not retried."""
    prefetched: dict[str, str | None] = {
        "package.json": WORKSPACE_REPO["package.json"],
        "packages/web/package.json": None,
    }
    parsed, fake, _ = run_with_workspaces(WORKSPACE_REPO, prefetched)
    assert fake.rounds == [["package-lock.json"]]
    declared = [(e.project_id, e.raw_name) for e in parsed.evidence if e.kind == "declared"]
    assert declared == [("node:.", "jest")]  # web's package.json could not be read


def test_package_json_sets_project_info() -> None:
    """engines / name from package.json land on the project."""
    _, _, projects = run_with_workspaces(WORKSPACE_REPO)
    web = next(project for project in projects if project.id == "node:packages/web")
    assert web.info == {"name": "web", "engines.node": ">=20"}


def test_yarn_and_pnpm_lockfiles_are_parsed() -> None:
    """yarn.lock and pnpm-lock.yaml go to their parsers; nothing is left 'not analyzed'."""
    parsed, fake = run(
        {
            "package.json": '{"dependencies": {"a": "1.0.0"}}',
            "yarn.lock": 'a@1.0.0:\n  version "1.0.0"\n',
            "app/package.json": '{"dependencies": {"b": "^2"}}',
            "app/pnpm-lock.yaml": (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
                "      b:\n        specifier: ^2\n        version: 2.1.0\n"
            ),
        }
    )
    assert parsed.not_analyzed == []
    assert [(e.raw_name, e.file_path, e.version_spec) for e in parsed.evidence] == [
        ("b", "app/package.json", "^2"),
        ("b", "app/pnpm-lock.yaml", "2.1.0"),
        ("a", "package.json", "1.0.0"),
        ("a", "yarn.lock", "1.0.0"),
    ]
    assert fake.rounds == [["app/package.json", "app/pnpm-lock.yaml", "package.json", "yarn.lock"]]


def test_files_without_a_parser_get_no_job() -> None:
    """A safety net: a file name no parser knows is skipped instead of crashing."""
    project = Project(id="node:.", path=".", ecosystem="node", manifests=["bun.lock"])
    assert initial_jobs([project]) == {}


# --- Docker files (M6) ------------------------------------------------------------------------

SHARED_DOCKERFILE = (
    "FROM python:3.12\n"
    "RUN apt-get install -y curl\n"
    "RUN pip install -r requirements.txt gunicorn $EXTRA\n"
    "RUN npm install -g pm2@5\n"
)


def test_a_dockerfile_shared_by_two_projects_is_attached_once() -> None:
    """A Dockerfile in a folder with a Python and a Node project (owner decision): downloaded
    and parsed once; the image and links go to the first project, pip installs to the Python
    project, npm installs to the Node project; issues and OS-package lines counted once."""
    files = {
        "app/requirements.txt": "flask\n",
        "app/package.json": "{}",
        "app/Dockerfile": SHARED_DOCKERFILE,
    }
    fake = FakeFiles(files)
    projects, _, _ = discover(fake.tree, AnalysisConfig(), {})
    parsed = parse_dependency_files(projects, fake.tree, fake.download)
    assert fake.rounds[0].count("app/Dockerfile") == 1
    docker_clues = [
        (item.raw_name, item.project_id, item.ecosystem)
        for item in parsed.evidence
        if item.file_path == "app/Dockerfile"
    ]
    assert docker_clues == [
        ("python", "node:app", "docker"),
        ("gunicorn", "python:app", "python"),
        ("pm2", "node:app", "node"),
    ]
    assert codes(parsed.issues) == ["UNRESOLVED_VARIABLE"]
    assert parsed.os_package_lines == 1
    assert [(p.id, [link.target for link in p.file_links]) for p in projects] == [
        ("node:app", ["requirements.txt"]),
        ("python:app", []),
    ]


def test_a_docker_file_of_one_project_keeps_every_clue() -> None:
    """Owned by a Node project only: its pip installs still belong to it (owner decision)."""
    parsed, _ = run({"web/package.json": "{}", "web/Dockerfile": SHARED_DOCKERFILE})
    owners = {item.project_id for item in parsed.evidence if item.file_path == "web/Dockerfile"}
    assert owners == {"node:web"}


def test_docker_links_are_kept_on_the_owning_project() -> None:
    """'pip install -r' and Compose 'build:' links land on the project that owns the file."""
    files = {
        "api/requirements.txt": "flask\n",
        "api/Dockerfile": "FROM python:3.12\nRUN pip install -r requirements.txt\n",
        "api/docker-compose.yml": "services:\n  api:\n    build: .\n",
    }
    fake = FakeFiles(files)
    projects, _, _ = discover(fake.tree, AnalysisConfig(), {})
    parse_dependency_files(projects, fake.tree, fake.download)
    links = [(link.file, link.line, link.target, link.how) for link in projects[0].file_links]
    assert links == [
        ("api/Dockerfile", 2, "requirements.txt", "pip -r"),
        ("api/docker-compose.yml", 3, "api/Dockerfile", "compose build"),
    ]
