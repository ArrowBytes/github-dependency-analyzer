"""End-to-end tests of analyze() with the offline FakeGitHubClient."""

from pathlib import Path

import pytest
from fake_github import FAKE_SHA, FIXTURE_REPOS, FakeGitHubClient

from analyzer.config import AnalysisConfig
from analyzer.errors import (
    EmptyRepo,
    InvalidURL,
    RateLimit,
    RepoNotFoundOrPrivate,
    UnsupportedRepo,
)
from analyzer.output.json_writer import result_to_dict
from analyzer.pipeline import NO_TOKEN_LIMITATION, TRUNCATED_LIMITATION, analyze
from analyzer.reconcile import NOTE_MAPPING_UNCERTAIN

URL = "https://github.com/octo/demo"
BASIC_REPO = FIXTURE_REPOS / "python_basic"
MONOREPO = FIXTURE_REPOS / "mixed_monorepo"
NODE_FULL = FIXTURE_REPOS / "node_full"
PYTHON_FULL = FIXTURE_REPOS / "python_full"
DOCKER_STACK = FIXTURE_REPOS / "docker_stack"


@pytest.fixture
def fake() -> FakeGitHubClient:
    """A fake GitHub serving the python_basic mini-repo as octo/demo."""
    return FakeGitHubClient(BASIC_REPO)


# --- the happy path --------------------------------------------------------------------------


def test_snapshot_pins_the_commit(fake: FakeGitHubClient) -> None:
    """The snapshot records the default branch and the exact commit SHA."""
    snapshot = analyze(URL, client=fake).snapshot
    assert (snapshot.owner, snapshot.repo, snapshot.branch) == ("octo", "demo", "main")
    assert snapshot.sha == FAKE_SHA
    assert snapshot.stamp().startswith(
        "Analysis of octo/demo @ main, commit abc1234 (committed 2026-11-28 10:14 UTC), analyzed "
    )


def test_requirements_files_become_dependencies(fake: FakeGitHubClient) -> None:
    """Every valid line of every requirements*.txt becomes a normalized dependency."""
    result = analyze(URL, client=fake)
    summary = [(d.name, d.version_certainty) for d in result.dependencies]
    assert summary == [
        ("flask", "exact"),
        ("pytest", "unbounded"),
        ("python-dotenv", "unbounded"),
        ("pyyaml", "constrained"),
        ("requests", "constrained"),
    ]
    assert [p.id for p in result.projects] == ["python:."]
    assert result.incomplete is False


def test_evidence_links_point_to_the_exact_line_at_the_sha(fake: FakeGitHubClient) -> None:
    """Each evidence item links to its line in GitHub at the pinned commit."""
    flask = analyze(URL, client=fake).dependencies[0]
    assert flask.evidence[0].file_url == (
        f"https://github.com/octo/demo/blob/{FAKE_SHA}/requirements.txt#L2"
    )


def test_bad_lines_are_issues_not_errors(fake: FakeGitHubClient) -> None:
    """The invalid line is reported as an issue; the run still succeeds ('-r' is followed)."""
    codes = [issue.code for issue in analyze(URL, client=fake).issues]
    assert codes == ["MALFORMED_LINE"]


def test_only_the_needed_files_are_downloaded(fake: FakeGitHubClient) -> None:
    """Remote-only rule: the requirements files and the selected source file are fetched."""
    analyze(URL, client=fake)
    assert sorted(fake.downloaded) == ["dev-requirements.txt", "main.py", "requirements.txt"]


def test_calls_happen_in_order_starting_with_preflight(fake: FakeGitHubClient) -> None:
    """Pre-flight first, then repo → commit → tree; 3 counted API calls."""
    result = analyze(URL, client=fake)
    assert fake.calls == ["rate_limit", "repo", "commit", "tree"]
    assert result.api_usage.calls_used == 3


def test_config_used_is_part_of_the_result(fake: FakeGitHubClient) -> None:
    """The settings of the run are stored with the result."""
    settings = AnalysisConfig(ecosystem="python")
    assert analyze(URL, settings, fake).config == settings


def test_ref_in_url_is_used_instead_of_default_branch(fake: FakeGitHubClient) -> None:
    """A /tree/<ref> URL analyzes that ref."""
    snapshot = analyze("https://github.com/octo/demo/tree/release-1", client=fake).snapshot
    assert fake.requested_refs == ["release-1"]
    assert snapshot.branch == "release-1"


# --- non-fatal problems: the run continues ---------------------------------------------------


def test_pyproject_only_project_is_read(tmp_path: Path) -> None:
    """A project with only pyproject.toml gets its dependencies from it."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\ndependencies = ['click']\n")
    fake = FakeGitHubClient(tmp_path)
    result = analyze(URL, client=fake)
    assert [p.id for p in result.projects] == ["python:."]
    assert [d.name for d in result.dependencies] == ["click"]
    assert result.issues == []
    assert fake.downloaded == ["pyproject.toml"]


def test_non_utf8_requirements_is_an_issue(tmp_path: Path) -> None:
    """A requirements.txt that is not UTF-8 text is skipped with an issue (not incomplete)."""
    (tmp_path / "requirements.txt").write_bytes(b"\xff\xfe\x00bad")
    result = analyze(URL, client=FakeGitHubClient(tmp_path))
    assert result.dependencies == []
    assert [issue.code for issue in result.issues] == ["NOT_TEXT"]
    assert result.incomplete is False


def test_oversized_manifest_is_skipped_before_download(tmp_path: Path) -> None:
    """A manifest over the size cap is never downloaded and is reported."""
    (tmp_path / "requirements.txt").write_text("flask\n" * 300)  # 1,800 bytes
    fake = FakeGitHubClient(tmp_path)
    result = analyze(URL, AnalysisConfig(max_manifest_size_mb=0.001), fake)  # 1,048 bytes
    assert fake.downloaded == []
    assert [issue.code for issue in result.issues] == ["FILE_TOO_LARGE"]


def test_failed_download_marks_the_run_incomplete() -> None:
    """A file that can't be downloaded after retries → partial result, marked INCOMPLETE."""
    fake = FakeGitHubClient(BASIC_REPO, failing_files=("requirements.txt",))
    result = analyze(URL, client=fake)
    assert result.incomplete is True
    rows = [(d.name, d.status) for d in result.dependencies]
    assert rows == [  # the other file still counts; main.py's imports are now undeclared
        ("flask", "Observed but not declared"),
        ("pytest", "Declared but not observed"),
        ("requests", "Observed but not declared"),
    ]
    assert result.missed_files == ["requirements.txt"]
    assert any(text.startswith("INCOMPLETE") for text in result.limitations)
    assert [issue.code for issue in result.issues] == ["DOWNLOAD_FAILED"]


def test_truncated_tree_continues_with_a_limitation() -> None:
    """A truncated file list is analyzed anyway, with a limitation and an issue."""
    result = analyze(URL, client=FakeGitHubClient(BASIC_REPO, truncated=True))
    assert TRUNCATED_LIMITATION in result.limitations
    assert result.issues[0].code == "TREE_TRUNCATED"
    assert result.dependencies


def test_missing_token_adds_a_limitation() -> None:
    """Without a token the run still works but warns about the 60-calls-per-hour limit."""
    result = analyze(URL, client=FakeGitHubClient(BASIC_REPO, has_token=False))
    assert NO_TOKEN_LIMITATION in result.limitations
    assert result.api_usage.has_token is False


# --- fatal problems: the run stops -----------------------------------------------------------


def test_invalid_url_is_rejected_before_any_github_call(fake: FakeGitHubClient) -> None:
    """A bad URL fails fast with InvalidURL and GitHub is never asked."""
    with pytest.raises(InvalidURL):
        analyze("https://gitlab.com/octo/demo", client=fake)
    assert fake.calls == []


def test_preflight_stops_before_any_real_work() -> None:
    """With too few API calls left, the run stops after the free pre-flight check."""
    fake = FakeGitHubClient(BASIC_REPO, calls_left=2)
    with pytest.raises(RateLimit, match="Stopped before starting"):
        analyze(URL, client=fake)
    assert fake.calls == ["rate_limit"]


def test_unknown_repo_raises_not_found(fake: FakeGitHubClient) -> None:
    """A repo GitHub doesn't know raises RepoNotFoundOrPrivate."""
    with pytest.raises(RepoNotFoundOrPrivate):
        analyze("https://github.com/octo/missing", client=fake)


def test_private_repo_raises_not_found_or_private() -> None:
    """A private repo is refused."""
    with pytest.raises(RepoNotFoundOrPrivate, match="private"):
        analyze(URL, client=FakeGitHubClient(BASIC_REPO, private=True))


def test_empty_repo_raises_empty_repo() -> None:
    """A repo with no commits raises EmptyRepo."""
    with pytest.raises(EmptyRepo):
        analyze(URL, client=FakeGitHubClient(BASIC_REPO, empty=True))


def test_repo_without_projects_is_unsupported(tmp_path: Path) -> None:
    """A repo with no Python or Node.js project stops with UnsupportedRepo."""
    (tmp_path / "main.go").write_text("package main\n")
    with pytest.raises(UnsupportedRepo):
        analyze(URL, client=FakeGitHubClient(tmp_path))


# --- discovery end to end (mixed monorepo fixture) -------------------------------------------


@pytest.fixture
def monorepo_result():
    """analyze() on the mixed_monorepo fixture, plus the fake so tests can see downloads."""
    fake = FakeGitHubClient(MONOREPO)
    return analyze(URL, client=fake), fake


def test_monorepo_projects_are_discovered(monorepo_result) -> None:
    """Root Node workspace with 2 members, a Python backend; node_modules is ignored."""
    result, _ = monorepo_result
    assert [p.id for p in result.projects] == [
        "node:.",
        "python:backend",
        "node:packages/ui",
        "node:packages/web",
    ]
    assert result.discovery.monorepo_reason == "Yes, 4 projects (workspaces)"
    web = result.projects[3]
    assert web.workspace_root == "."
    assert web.lockfiles == ["package-lock.json"]
    assert web.test_files == ["packages/web/src/index.test.js"]


def test_monorepo_backend_files_are_assigned(monorepo_result) -> None:
    """The requirements/ folder, sources, tests and Dockerfile all belong to the backend."""
    result, _ = monorepo_result
    backend = result.projects[1]
    assert backend.manifests == ["backend/requirements.txt", "backend/requirements/dev.txt"]
    assert backend.source_files == ["backend/app/main.py", "backend/tests/test_main.py"]
    assert backend.docker_files == ["backend/Dockerfile"]
    assert result.projects[0].docker_files == ["docker-compose.yml"]


def test_monorepo_dependencies_come_from_each_project(monorepo_result) -> None:
    """Each workspace member's package.json, the backend's requirements files and the Docker
    images (the root Compose file belongs to the root Node project) are read."""
    result, _ = monorepo_result
    assert [(d.name, d.project_id, d.ecosystem) for d in result.dependencies] == [
        ("postgres", "node:.", "docker"),
        ("lodash", "node:packages/ui", "node"),
        ("@testing-library/react", "node:packages/web", "node"),  # imported by a test only
        ("react", "node:packages/web", "node"),
        ("fastapi", "python:backend", "python"),
        ("pytest", "python:backend", "python"),
        ("python", "python:backend", "docker"),
    ]


def test_monorepo_downloads_each_needed_file_once(monorepo_result) -> None:
    """Remote-only rule: dependency files, Docker files and source files, each once."""
    _, fake = monorepo_result
    assert len(fake.downloaded) == len(set(fake.downloaded))  # nothing fetched twice
    assert sorted(fake.downloaded) == [
        "backend/Dockerfile",
        "backend/app/main.py",
        "backend/requirements.txt",
        "backend/requirements/dev.txt",
        "backend/tests/test_main.py",
        "docker-compose.yml",
        "package-lock.json",
        "package.json",
        "packages/ui/index.ts",
        "packages/ui/package.json",
        "packages/web/package.json",
        "packages/web/src/index.js",
        "packages/web/src/index.test.js",
    ]


def test_monorepo_lists_unsupported_files_as_a_limitation(monorepo_result) -> None:
    """conda/environment.yml is found but not analyzed, and the limitations say so."""
    result, _ = monorepo_result
    assert [item.path for item in result.discovery.not_analyzed] == ["conda/environment.yml"]
    assert any("found but not analyzed" in text for text in result.limitations)


def test_source_cap_adds_a_limitation_and_an_issue() -> None:
    """With a cap of 2 the run says how many source files were selected."""
    result = analyze(URL, AnalysisConfig(max_source_files=2), FakeGitHubClient(MONOREPO))
    assert "Source-file limit: 2 of 5 source files are selected for scanning." in (
        result.limitations
    )
    assert "SOURCE_CAP_REACHED" in [issue.code for issue in result.issues]


# --- Python dependency files end to end (python_full fixture) --------------------------------


@pytest.fixture
def python_full():
    """analyze() on the python_full fixture, plus the fake so tests can see downloads."""
    fake = FakeGitHubClient(PYTHON_FULL)
    return analyze(URL, client=fake), fake


def test_python_full_dependencies(python_full) -> None:
    """Includes, constraints, git refs and Pipfile.lock versions all reach the inventory;
    flask is pinned to 3.1.3 in requirements.txt but 3.0.0 in requirements-dev.txt (M9)."""
    result, _ = python_full
    summary = [
        (d.project_id, d.name, d.scopes, d.version_certainty, d.version_source, d.resolved_version)
        for d in result.dependencies
    ]
    assert summary == [
        ("python:.", "flask", ["dev", "runtime"], "conflicting", "conflict", None),
        (
            "python:.",
            "google-cloud-storage",
            ["runtime (inferred)"],
            "unknown",
            "not declared",
            None,
        ),
        ("python:.", "mylib", ["runtime"], "unbounded", "git branch", None),
        ("python:.", "pytest", ["dev"], "constrained", "range in manifest", None),
        ("python:.", "python-dateutil", ["runtime (inferred)"], "unknown", "not declared", None),
        ("python:.", "requests", ["runtime"], "exact", "constraints file", "2.32.3"),
        ("python:legacy", "nose", ["test"], "unbounded", "none", None),
        ("python:legacy", "pyyaml", ["optional"], "unbounded", "none", None),
        ("python:legacy", "six", ["runtime"], "constrained", "range in manifest", None),
        ("python:pdm_app", "httpx", ["runtime"], "constrained", "range in manifest", None),
        ("python:poetry_app", "httpx", ["runtime"], "exact", "lockfile", "0.27.2"),
        ("python:poetry_app", "pytest", ["dev"], "exact", "lockfile", "8.3.3"),
        ("python:service", "fastapi", ["runtime"], "exact", "lockfile", "0.115.0"),
        ("python:service", "httpx", ["runtime (inferred)"], "unknown", "not declared", None),
        ("python:service", "pytest", ["dev"], "exact", "lockfile", "8.3.4"),
        ("python:service", "ujson", ["runtime (inferred)"], "unknown", "not declared", None),
        ("python:uv_app", "rich", ["runtime"], "exact", "lockfile", "13.9.2"),
        ("python:uv_app", "ruff", ["dev"], "exact", "lockfile", "0.6.9"),
    ]


def test_python_full_transitive_names_are_counted_not_listed(python_full) -> None:
    """Constraint-only and lockfile-only names are just counted, per project."""
    result, _ = python_full
    assert [(p.id, p.transitive_ignored_count) for p in result.projects] == [
        ("python:.", 1),  # urllib3
        ("python:legacy", 0),
        ("python:pdm_app", 0),
        ("python:poetry_app", 1),  # anyio
        ("python:service", 2),  # starlette, pydantic
        ("python:uv_app", 1),  # markdown-it-py
    ]


def test_python_full_downloads_follow_includes(python_full) -> None:
    """The -r/-c targets that discovery doesn't list are downloaded too, plus the Python source."""
    _, fake = python_full
    assert sorted(fake.downloaded) == [
        "app/main.py",
        "constraints.txt",
        "legacy/old.py",
        "legacy/setup.cfg",
        "legacy/setup.py",
        "pdm_app/pyproject.toml",
        "poetry_app/plugins.py",
        "poetry_app/poetry.lock",
        "poetry_app/pyproject.toml",
        "requirements-dev.txt",
        "requirements.txt",
        "requirements/base.in",
        "service/Pipfile",
        "service/Pipfile.lock",
        "service/api.py",
        "service/tests/test_api.py",
        "uv_app/notebooks/explore.ipynb",
        "uv_app/pyproject.toml",
        "uv_app/uv.lock",
    ]


def test_python_full_pdm_section_is_found_but_not_analyzed(python_full) -> None:
    """The PDM dev-dependencies section joins discovery's 'found but not analyzed' list."""
    result, _ = python_full
    assert [item.path for item in result.discovery.not_analyzed] == ["pdm_app/pyproject.toml"]
    assert any("found but not analyzed" in text for text in result.limitations)


def test_python_full_issues_and_links(python_full) -> None:
    """The missing include, the Python 2 file and the computed dynamic import are reported;
    evidence from an included file links to its line."""
    result, _ = python_full
    assert [(i.code, i.file) for i in result.issues] == [
        ("INCLUDE_NOT_FOUND", "requirements-dev.txt"),
        ("MALFORMED_SOURCE", "legacy/old.py"),
        ("DYNAMIC_IMPORT_UNKNOWN", "poetry_app/plugins.py"),
    ]
    requests = next(d for d in result.dependencies if d.name == "requests")
    links = sorted(item.file_url.rsplit("/", 2)[-2:][-1] for item in requests.evidence)
    assert links == ["base.in#L2", "constraints.txt#L2"]


def test_python_full_import_statuses(python_full) -> None:
    """An import of a declared package → 'Declared and observed' (also from a test file, a
    notebook, a Python 2 file read line by line, or under another name: 'import yaml' for
    pyyaml); an undeclared import → 'Observed but not declared' (also a type-only or optional
    one); a declared package with no import in a scanned project → 'Declared but not observed'
    (M9); a dynamic-only import stays 'Unable to determine'; pdm_app has no source files, so it
    was not scanned (also 'Unable to determine'); 'os' (stdlib) and 'app' (the project's
    own folder) give no row."""
    result, _ = python_full
    found = [(d.project_id, d.name, d.status, d.observed) for d in result.dependencies]
    not_observed = "Declared but not observed"
    assert found == [
        ("python:.", "flask", "Conflicting declaration", True),  # 3.1.3 vs 3.0.0
        ("python:.", "google-cloud-storage", "Observed but not declared", True),
        ("python:.", "mylib", not_observed, False),
        ("python:.", "pytest", not_observed, False),
        ("python:.", "python-dateutil", "Observed but not declared", True),
        ("python:.", "requests", not_observed, False),
        ("python:legacy", "nose", "Declared and observed", True),
        ("python:legacy", "pyyaml", "Declared and observed", True),  # 'import yaml'
        ("python:legacy", "six", "Declared and observed", True),
        ("python:pdm_app", "httpx", "Unable to determine", False),
        ("python:poetry_app", "httpx", "Unable to determine", True),  # dynamic only
        ("python:poetry_app", "pytest", not_observed, False),
        ("python:service", "fastapi", "Declared and observed", True),
        ("python:service", "httpx", "Observed but not declared", True),  # type-only
        ("python:service", "pytest", "Declared and observed", True),
        ("python:service", "ujson", "Observed but not declared", True),  # optional
        ("python:uv_app", "rich", "Declared and observed", True),
        ("python:uv_app", "ruff", not_observed, False),
    ]
    notes = {(d.project_id, d.name): d.notes for d in result.dependencies}
    assert notes[("python:pdm_app", "httpx")][0].startswith("Source-code imports were not")
    assert notes[("python:legacy", "pyyaml")] == [
        "Imported as 'yaml' (matched by data/import_map.yaml)."
    ]
    assert notes[("python:.", "google-cloud-storage")] == [
        "Imported as 'google.cloud.storage' (matched by namespace)."
    ]
    assert notes[("python:uv_app", "ruff")][0].startswith("No import of this package was found")
    assert notes[("python:service", "ujson")] == [NOTE_MAPPING_UNCERTAIN]
    assert notes[("python:poetry_app", "httpx")][0].startswith("Only loaded by a dynamic")


def test_python_full_import_evidence(python_full) -> None:
    """Import clues link to their line; a notebook clue links to the file and names its cell;
    an import in a test file is tagged 'test'."""
    result, _ = python_full
    rows = {(d.project_id, d.name): d for d in result.dependencies}
    rich = [e for e in rows[("python:uv_app", "rich")].evidence if e.kind == "observed"][0]
    assert (rich.cell, rich.line, rich.location) == (2, 3, "rich.console")
    assert rich.file_url.endswith("/uv_app/notebooks/explore.ipynb")
    pytest_row = rows[("python:service", "pytest")]
    test_import = [e for e in pytest_row.evidence if e.kind == "observed"][0]
    assert (test_import.scope, test_import.tags) == ("test", ["test"])
    assert test_import.file_url.endswith("/service/tests/test_api.py#L1")
    assert pytest_row.scopes == ["dev"]  # scopes still come from declarations only


def test_python_full_import_limitations(python_full) -> None:
    """Guessed package names, set-aside local imports and computed dynamic imports are named
    as limitations; Python projects record their own name."""
    result, _ = python_full
    assert result.limitations[0].startswith("Imports are matched to packages by name, by swap")
    assert "2 imported name(s) that no project declares are not in" in result.limitations[0]
    assert "1 import(s) of the projects' own modules were set aside" in result.limitations[0]
    names = {project.id: project.info.get("name") for project in result.projects}
    assert (names["python:legacy"], names["python:uv_app"], names["python:."]) == (
        "legacy",
        "uv-app",
        None,
    )
    assert result.limitations[1] == (
        "1 dynamic import(s) use a computed module name, which can't be known without running "
        "the code."
    )


def test_imports_turned_off() -> None:
    """analyze_imports: false → no source file is selected or downloaded; a limitation says so."""
    fake = FakeGitHubClient(PYTHON_FULL)
    result = analyze(URL, AnalysisConfig(analyze_imports=False), fake)
    sources = [path for path in fake.downloaded if path.endswith(("old.py", "api.py", ".ipynb"))]
    assert sources == []
    assert result.limitations[0].startswith("Import analysis is turned off")
    flask = next(d for d in result.dependencies if d.name == "flask")
    assert flask.status == "Conflicting declaration"  # rule 1 still comes first
    assert {d.status for d in result.dependencies if d.name != "flask"} == {"Unable to determine"}
    assert result.discovery.source_files_total == 0


# --- Node dependency files end to end (node_full fixture) ------------------------------------


@pytest.fixture
def node_full():
    """analyze() on the node_full fixture (npm workspace), plus the fake to see downloads."""
    fake = FakeGitHubClient(NODE_FULL)
    return analyze(URL, client=fake), fake


def test_node_full_dependencies(node_full) -> None:
    """npm, yarn and pnpm lockfiles; workspace links; script use; imports in .js / .tsx /
    .mjs files (M7b); the matching lodash copy; @types/express counts as used because express
    is imported, and the undeclared react-dom import is a row of its own (M8)."""
    result, _ = node_full
    summary = [
        (d.project_id, d.name, d.ecosystem, d.scopes, d.version_certainty, d.version_source,
         d.resolved_version, d.status)
        for d in result.dependencies
    ]  # fmt: skip
    unable, observed = "Unable to determine", "Declared and observed"
    undeclared, not_observed = "Observed but not declared", "Declared but not observed"
    assert summary == [
        ("node:.", "typescript", "node", ["dev"], "exact", "lockfile", "5.6.3", observed),
        ("node:packages/api", "@types/express", "node", ["dev"], "exact", "lockfile", "4.17.21",
         observed),
        ("node:packages/api", "express", "node", ["runtime"], "exact", "lockfile", "4.19.2",
         observed),
        ("node:packages/api", "nodemon", "node", ["dev"], "exact", "lockfile", "3.1.7", observed),
        ("node:packages/legacy", "left-pad", "node", ["runtime"], "exact", "lockfile", "1.3.0",
         unable),  # from packages/legacy/yarn.lock
        ("node:packages/web", "api", "node", ["runtime"], "unknown", "workspace package", None,
         observed),
        ("node:packages/web", "react", "node", ["runtime"], "exact", "lockfile", "18.3.1",
         observed),
        ("node:packages/web", "react-dom", "node", ["runtime (inferred)"], "unknown",
         "not declared", None, undeclared),
        ("node:tools", "prettier", "node", ["dev"], "exact", "lockfile", "3.3.3", observed),
        ("node:tools/cli", "chalk", "node", ["runtime"], "exact", "lockfile", "5.3.0", observed),
        ("node:tools/cli", "lodash", "node", ["runtime"], "exact", "lockfile", "4.17.21",
         observed),  # 'lodash/fp'
        ("node:tools/cli", "shared", "node", ["runtime"], "unknown", "workspace package", None,
         not_observed),
        ("node:tools/cli", "yargs", "node", ["runtime"], "exact", "lockfile", "17.7.2",
         not_observed),
        ("node:tools/shared", "lodash", "node", ["runtime"], "exact", "lockfile", "3.10.1",
         unable),
    ]  # fmt: skip


def test_node_full_pnpm_picks_the_copy_package_json_asked_for(node_full) -> None:
    """tools/pnpm-lock.yaml holds lodash 3.10.1 and 4.17.21; cli asked ^4.17.0 → 4.17.21.

    The lockfile line used is the importer entry whose specifier matches package.json.
    """
    result, _ = node_full
    lodash = next(d for d in result.dependencies if d.project_id == "node:tools/cli"
                  and d.name == "lodash")  # fmt: skip
    matched = [e for e in lodash.evidence if e.requested == "^4.17.0"]
    assert [(e.file_path, e.line, e.version_spec) for e in matched] == [
        ("tools/cli/package.json", 5, "^4.17.0"),
        ("tools/pnpm-lock.yaml", 26, "4.17.21"),
    ]


def test_node_full_evidence_links_to_the_right_lines(node_full) -> None:
    """React (package.json, any case), react (lockfile) and the imports merge; all link to
    their lines; the TypeScript 'import type' is tagged type-only."""
    result, _ = node_full
    react = next(d for d in result.dependencies if d.name == "react")
    assert [(e.raw_name, e.file_path, e.line, e.tags) for e in react.evidence] == [
        ("react", "package-lock.json", 37, ["lock-entry"]),  # evidence follows file path order
        ("React", "packages/web/package.json", 5, []),
        ("react", "packages/web/src/App.js", 1, []),
        ("react", "packages/web/src/main.tsx", 3, ["type-only"]),
    ]
    assert react.evidence[1].file_url.endswith("/packages/web/package.json#L5")
    assert react.evidence[3].file_url.endswith("/packages/web/src/main.tsx#L3")


def test_node_full_aliases_and_builtins_are_not_packages(node_full) -> None:
    """'@web/App' (tsconfig.app.json, via references) and '@shared/utils' (tsconfig.base.json,
    via extends) are the project's own files; 'node:fs' and 'path' are Node built-ins; only
    react-dom is an imported package without a declaration."""
    result, _ = node_full
    assert "1 imported name(s) that no project declares" in result.limitations[0]
    names = {e.raw_name for d in result.dependencies for e in d.evidence if e.kind == "observed"}
    assert not {"@web/App", "@shared/utils", "fs", "path"} & names


def test_node_full_projects_info_and_transitive_counts(node_full) -> None:
    """Project facts from package.json; lockfile names not declared are only counted."""
    result, _ = node_full
    assert [(p.id, p.info, p.transitive_ignored_count) for p in result.projects] == [
        ("node:.", {"name": "node-full", "engines.node": ">=20", "packageManager": "npm@10.8.2"},
         5),
        ("node:packages/api", {"name": "api"}, 3),
        ("node:packages/legacy", {"name": "legacy"}, 6),
        ("node:packages/web", {"name": "web"}, 5),
        ("node:tools", {"name": "tools"}, 4),
        ("node:tools/cli", {"name": "cli"}, 2),  # cliui, prettier
        ("node:tools/shared", {"name": "shared"}, 4),
    ]  # fmt: skip


def test_node_full_downloads_each_file_once(node_full) -> None:
    """package.json files come from discovery's download; each lockfile, source file and
    tsconfig (with the files it extends and references) is fetched once."""
    _, fake = node_full
    assert len(fake.downloaded) == len(set(fake.downloaded))
    assert sorted(fake.downloaded) == [
        "package-lock.json",
        "package.json",
        "packages/api/package.json",
        "packages/api/src/index.js",
        "packages/legacy/package.json",
        "packages/legacy/yarn.lock",
        "packages/web/package.json",
        "packages/web/src/App.js",
        "packages/web/src/main.tsx",
        "packages/web/tsconfig.app.json",
        "packages/web/tsconfig.json",
        "tools/cli/package.json",
        "tools/cli/src/index.mjs",
        "tools/package.json",
        "tools/pnpm-lock.yaml",
        "tools/pnpm-workspace.yaml",
        "tools/shared/package.json",
        "tsconfig.base.json",
    ]


def test_node_full_has_nothing_unparsed_and_one_info_issue(node_full) -> None:
    """Every Node lockfile kind is read; the only issue is the computed import() in main.tsx."""
    result, _ = node_full
    assert result.discovery.not_analyzed == []
    assert [(i.code, i.file) for i in result.issues] == [
        ("DYNAMIC_IMPORT_UNKNOWN", "packages/web/src/main.tsx")
    ]
    assert result.discovery.monorepo_reason == "Yes, 7 projects (workspaces)"


# --- Docker and Compose end to end (docker_stack fixture) -------------------------------------


@pytest.fixture(scope="module")
def docker_stack():
    """docker_stack: Compose files outside every project, and a Python API with a Dockerfile."""
    fake = FakeGitHubClient(DOCKER_STACK)
    return analyze(URL, client=fake), fake


def test_docker_stack_rows(docker_stack) -> None:
    """Images become 'Declared (infrastructure)' rows; Compose files outside every project
    form the repo-level 'infrastructure:.' group; postgres from two Compose files is one row;
    the Dockerfile's 'npm install -g pm2' is a Node row of the Python project."""
    result, _ = docker_stack
    found = [
        (d.project_id, d.ecosystem, d.name, d.declared_specs, d.version_certainty)
        for d in result.dependencies
    ]
    assert found == [
        ("infrastructure:.", "docker", "nginx", ["latest"], "unbounded"),
        ("infrastructure:.", "docker", "postgres", ["16-alpine"], "constrained"),
        ("infrastructure:.", "docker", "redis", [], "unbounded"),
        ("python:api", "python", "fastapi", ["==0.115.0"], "exact"),
        ("python:api", "node", "pm2", ["5.4.2"], "exact"),
        ("python:api", "docker", "python", ["3.12-slim"], "constrained"),
    ]
    statuses = {d.ecosystem: d.status for d in result.dependencies}
    assert statuses == {
        "docker": "Declared (infrastructure)",
        "python": "Unable to determine",
        "node": "Unable to determine",
    }
    postgres = result.dependencies[1]
    assert [item.file_path for item in postgres.evidence] == [
        "deploy/compose.prod.yml",
        "docker-compose.yml",
    ]


def test_docker_stack_projects_and_links(docker_stack) -> None:
    """The infrastructure group has no manifest and is not counted as a project; file links
    show which Dockerfile a Compose service builds and which file pip installs from."""
    result, _ = docker_stack
    groups = [(p.id, p.ecosystem, p.has_manifest, p.docker_files) for p in result.projects]
    assert groups == [
        ("infrastructure:.", "docker", False, ["deploy/compose.prod.yml", "docker-compose.yml"]),
        ("python:api", "python", True, ["api/Dockerfile"]),
    ]
    links = {
        p.id: [(link.file, link.line, link.target, link.how) for link in p.file_links]
        for p in result.projects
    }
    assert links == {
        "infrastructure:.": [("docker-compose.yml", 3, "api/Dockerfile", "compose build")],
        "python:api": [("api/Dockerfile", 5, "requirements.txt", "pip -r")],
    }  # fmt: skip
    assert result.discovery.monorepo is False  # one real project


def test_docker_stack_limitations_and_downloads(docker_stack) -> None:
    """OS packages are named as out of scope; the old 'not parsed yet' note is gone; only
    dependency and Docker files are downloaded."""
    result, fake = docker_stack
    assert any("operating-system packages" in text for text in result.limitations)
    assert not any("not parsed yet" in text for text in result.limitations)
    assert sorted(fake.downloaded) == [
        "api/Dockerfile",
        "api/requirements.txt",
        "deploy/compose.prod.yml",
        "docker-compose.yml",
    ]
    assert result.issues == []


def test_ecosystem_filter_keeps_images_but_drops_other_installs() -> None:
    """With 'ecosystem: python' the Dockerfile's Node install is dropped; images stay."""
    result = analyze(URL, AnalysisConfig(ecosystem="python"), FakeGitHubClient(DOCKER_STACK))
    assert [(d.ecosystem, d.name) for d in result.dependencies] == [
        ("docker", "nginx"),
        ("docker", "postgres"),
        ("docker", "redis"),
        ("python", "fastapi"),
        ("docker", "python"),
    ]


def test_json_output_includes_ecosystem_and_links(docker_stack) -> None:
    """The saved JSON carries each row's ecosystem and each project's file links."""
    result, _ = docker_stack
    data = result_to_dict(result)
    assert data["dependencies"][0]["ecosystem"] == "docker"
    assert data["projects"][0]["file_links"][0]["how"] == "compose build"


# --- M9: hiding dev / test dependencies -------------------------------------------------------


def test_include_dev_false_hides_dev_and_test_only_rows() -> None:
    """Rows whose scopes are all dev/test are hidden; flask (dev + runtime) stays; a
    limitation says how many were hidden."""
    result = analyze(URL, AnalysisConfig(include_dev=False), FakeGitHubClient(PYTHON_FULL))
    kept = {(d.project_id, d.name) for d in result.dependencies}
    hidden = {("python:.", "pytest"), ("python:legacy", "nose"), ("python:poetry_app", "pytest"),
              ("python:service", "pytest"), ("python:uv_app", "ruff")}  # fmt: skip
    assert not kept & hidden
    assert ("python:.", "flask") in kept
    assert all(set(d.scopes) - {"dev", "test"} for d in result.dependencies)
    assert (
        "5 dependency row(s) used only for development or tests are hidden (include_dev: false)."
        in result.limitations
    )


def test_include_tests_false_hides_test_only_rows() -> None:
    """Only rows whose scopes are all 'test' go; dev rows stay."""
    config = AnalysisConfig(include_tests=False)
    result = analyze(URL, config, FakeGitHubClient(PYTHON_FULL))
    names = {(d.project_id, d.name) for d in result.dependencies}
    assert ("python:legacy", "nose") not in names
    assert ("python:uv_app", "ruff") in names
    assert any(text.endswith("(include_tests: false).") for text in result.limitations)


def test_nothing_hidden_by_default(python_full) -> None:
    """With the defaults no row is hidden and no limitation mentions it."""
    result, _ = python_full
    assert not any("are hidden" in text for text in result.limitations)


# --- M10: observations end to end ------------------------------------------------------------


def test_python_full_observations(python_full) -> None:
    """The fixture's housekeeping notes, in their fixed order (project → severity → code)."""
    result, _ = python_full
    found = [(o.project_id, o.severity, o.code, o.dependency) for o in result.observations]
    assert found == [
        ("python:.", "warning", "OBS-02", None),
        ("python:.", "warning", "OBS-04", "google-cloud-storage"),
        ("python:.", "warning", "OBS-04", "python-dateutil"),
        ("python:.", "warning", "OBS-07", "mylib"),  # git branch 'main'
        ("python:.", "warning", "OBS-10", "flask"),  # 3.1.3 vs 3.0.0
        ("python:.", "info", "OBS-05", "mylib"),
        ("python:.", "info", "OBS-05", "pytest"),
        ("python:.", "info", "OBS-05", "requests"),
        ("python:.", "info", "OBS-09", "flask"),
        ("python:legacy", "warning", "OBS-01", "nose"),
        ("python:legacy", "warning", "OBS-01", "pyyaml"),
        ("python:legacy", "warning", "OBS-02", None),
        ("python:pdm_app", "warning", "OBS-02", None),
        ("python:poetry_app", "info", "OBS-05", "pytest"),
        ("python:poetry_app", "info", "OBS-12", "httpx"),  # dynamic import only
        ("python:service", "warning", "OBS-04", "httpx"),
        ("python:service", "warning", "OBS-04", "ujson"),
        ("python:service", "info", "OBS-01", "fastapi"),  # Pipfile '*', locked
        ("python:uv_app", "info", "OBS-01", "ruff"),
        ("python:uv_app", "info", "OBS-05", "ruff"),
    ]
    flask = next(o for o in result.observations if o.code == "OBS-10")
    assert [link.url.rsplit("/", 1)[-1] for link in flask.evidence] == [
        "requirements-dev.txt#L7",
        "requirements.txt#L5",
    ]


def test_node_full_and_docker_observations(node_full) -> None:
    """Two lockfiles for a workspace member with its own yarn.lock; images with a moving tag;
    a Node package installed only by a Dockerfile RUN line."""
    result, _ = node_full
    assert [(o.project_id, o.code, o.dependency) for o in result.observations if
            o.severity == "warning"] == [
        ("node:packages/legacy", "OBS-11", None),
        ("node:packages/web", "OBS-04", "react-dom"),
    ]  # fmt: skip
    docker = analyze(URL, client=FakeGitHubClient(DOCKER_STACK))
    assert [(o.code, o.dependency) for o in docker.observations] == [
        ("OBS-06", "nginx"),
        ("OBS-06", "redis"),
        ("OBS-02", None),
        ("OBS-13", "pm2"),
    ]


def test_hidden_rows_get_no_observations() -> None:
    """With include_dev: false the dev-only pytest rows give no OBS-05."""
    result = analyze(URL, AnalysisConfig(include_dev=False), FakeGitHubClient(PYTHON_FULL))
    assert not any(o.dependency == "pytest" for o in result.observations)
    assert any(o.code == "OBS-02" for o in result.observations)


def test_node_full_reads_overrides(node_full) -> None:
    """npm 'overrides' in the root package.json land on the root project (nested ones too);
    members keep their own (empty) list and inherit the root's only in OBS-03."""
    result, _ = node_full
    overrides = {p.id: p.overrides for p in result.projects if p.overrides}
    assert overrides == {"node:.": ["express", "qs"]}
