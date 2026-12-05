"""Tests for discovery (spec 5.4), using small file lists built in code (no network, no files)."""

import json
import random

import pytest

from analyzer.config import AnalysisConfig
from analyzer.discovery import (
    discover,
    glob_matches,
    is_docker_file,
    is_requirements_file,
    is_test_file,
    workspace_files,
)
from analyzer.errors import InvalidConfig, UnsupportedRepo
from analyzer.github_client import Tree, TreeEntry
from analyzer.models import Discovery, Issue, Project

SMALL = 100  # bytes: every fake file is this big unless a test says otherwise


def make_tree(*paths: str, sizes: dict[str, int] | None = None) -> Tree:
    """A fake GitHub file list with the given file paths."""
    sizes = sizes or {}
    return Tree([TreeEntry(path, "blob", sizes.get(path, SMALL)) for path in paths], False)


def run(
    *paths: str,
    config: AnalysisConfig | None = None,
    texts: dict[str, str] | None = None,
    sizes: dict[str, int] | None = None,
) -> tuple[list[Project], Discovery, list[Issue]]:
    """Run discover() on a fake file list."""
    return discover(make_tree(*paths, sizes=sizes), config or AnalysisConfig(), texts or {})


def ids(projects: list[Project]) -> list[str]:
    """The project ids, in the order discover() returned them."""
    return [project.id for project in projects]


def by_id(projects: list[Project], project_id: str) -> Project:
    """The project with this id."""
    return next(project for project in projects if project.id == project_id)


def package_json(**fields: object) -> str:
    """package.json text with the given top-level fields."""
    return json.dumps({"name": "x", **fields})


# --- recognising files ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("requirements.txt", True),
        ("requirements-dev.txt", True),
        ("dev-requirements.txt", True),
        ("backend/requirements_test.txt", True),
        ("requirements/base.txt", True),
        ("requirements/notes.md", False),
        ("README.txt", False),
        ("requirements.in", False),
    ],
)
def test_requirements_file_names(path: str, expected: bool) -> None:
    """requirements*.txt-style names and any .txt in a requirements/ folder are manifests."""
    assert is_requirements_file(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/helpers.py", True),
        ("src/test/util.js", True),
        ("src/__tests__/app.js", True),
        ("spec/models.rb.js", True),
        ("test_app.py", True),
        ("app_test.py", True),
        ("conftest.py", True),
        ("src/button.test.tsx", True),
        ("src/button.spec.js", True),
        ("src/testing.py", False),
        ("src/contest.py", False),
        ("latest/app.py", False),
    ],
)
def test_test_file_names(path: str, expected: bool) -> None:
    """Test folders and test file-name patterns from spec 5.4."""
    assert is_test_file(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("Dockerfile", True),
        ("Dockerfile.dev", True),
        ("deploy/api.dockerfile", True),
        ("docker-compose.yml", True),
        ("docker-compose.prod.yaml", True),
        ("compose.yaml", True),
        ("dockerfile_notes.md", False),
        ("compose.json", False),
        ("config.yml", False),
    ],
)
def test_docker_file_names(path: str, expected: bool) -> None:
    """Dockerfile, Dockerfile.*, *.dockerfile, docker-compose*.y(a)ml, compose*.y(a)ml."""
    assert is_docker_file(path) is expected


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("packages/*", "packages/web", True),
        ("packages/*", "packages/web/sub", False),
        ("packages/*", "apps/web", False),
        ("packages/**", "packages/a/b", True),
        ("**/pkg-*", "deep/down/pkg-x", True),
        ("apps/web", "apps/web", True),
        ("apps/we?", "apps/web", True),
    ],
)
def test_workspace_globs(pattern: str, path: str, expected: bool) -> None:
    """'*' matches one folder name, '**' any number of folders."""
    assert glob_matches(pattern, path) is expected


# --- project markers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "marker",
    [
        "pyproject.toml",
        "Pipfile",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "dev-requirements.txt",
    ],
)
def test_each_python_marker_makes_a_project(marker: str) -> None:
    """Every Python marker from spec 5.4 creates a Python project in its folder."""
    projects, discovery, _ = run(marker, "app.py")
    assert ids(projects) == ["python:."]
    assert projects[0].manifests == [marker]
    assert (discovery.monorepo, discovery.monorepo_reason) == (False, "No, 1 project")


def test_package_json_makes_a_node_project() -> None:
    """package.json marks a Node project."""
    projects, _, _ = run("web/package.json", "web/index.js")
    assert ids(projects) == ["node:web"]
    assert projects[0].source_files == ["web/index.js"]


def test_requirements_subfolder_belongs_to_its_parent() -> None:
    """backend/requirements/*.txt are manifests of the backend project, not a new project."""
    projects, _, _ = run("backend/requirements.txt", "backend/requirements/dev.txt")
    assert ids(projects) == ["python:backend"]
    assert projects[0].manifests == ["backend/requirements.txt", "backend/requirements/dev.txt"]


def test_folder_with_both_ecosystems_is_two_projects() -> None:
    """A folder with package.json and requirements.txt is a Python and a Node project."""
    projects, discovery, _ = run("package.json", "requirements.txt")
    assert ids(projects) == ["node:.", "python:."]
    assert (discovery.monorepo, discovery.monorepo_reason) == (True, "Yes, 2 projects")


def test_projects_in_several_folders_make_a_monorepo() -> None:
    """More than one project → monorepo, with the count as the reason."""
    projects, discovery, _ = run("api/pyproject.toml", "worker/pyproject.toml", "web/package.json")
    assert ids(projects) == ["python:api", "node:web", "python:worker"]  # by folder, then ecosystem
    assert discovery.monorepo_reason == "Yes, 3 projects"


# --- lockfiles --------------------------------------------------------------------------------


def test_lockfiles_attach_to_the_same_folder_and_ecosystem() -> None:
    """poetry.lock goes to the Python project, yarn.lock to the Node project next to it."""
    projects, _, _ = run("pyproject.toml", "poetry.lock", "package.json", "yarn.lock")
    assert by_id(projects, "python:.").lockfiles == ["poetry.lock"]
    assert by_id(projects, "node:.").lockfiles == ["yarn.lock"]


def test_lockfile_without_manifest_is_logged_not_attached() -> None:
    """A lockfile with no manifest beside it is skipped with a reason."""
    projects, discovery, _ = run("requirements.txt", "old/Pipfile.lock")
    assert projects[0].lockfiles == []
    entry = next(item for item in discovery.log if item.path == "old/Pipfile.lock")
    assert (entry.action, entry.reason) == (
        "skipped",
        "lockfile with no manifest in the same folder",
    )


# --- ignored folders --------------------------------------------------------------------------


def test_ignored_folders_are_skipped_and_logged_once() -> None:
    """Files under node_modules/.venv are never projects; each folder is one log line."""
    projects, discovery, _ = run(
        "package.json",
        "node_modules/a/package.json",
        "node_modules/b/index.js",
        "web/node_modules/c/package.json",
        ".venv/lib/site.py",
    )
    assert ids(projects) == ["node:."]
    skipped = {(e.path, e.files) for e in discovery.log if e.reason == "ignored folder"}
    assert skipped == {("node_modules/", 2), ("web/node_modules/", 1), (".venv/", 1)}
    assert discovery.files_skipped == 4


def test_ignored_folders_come_from_the_config() -> None:
    """A custom ignored_dirs list replaces the default one."""
    config = AnalysisConfig(ignored_dirs=["legacy"])
    projects, _, _ = run("requirements.txt", "legacy/setup.py", "build/setup.py", config=config)
    assert ids(projects) == ["python:.", "python:build"]


# --- Node workspaces --------------------------------------------------------------------------


def workspace_repo(root_package: str) -> tuple[list[Project], Discovery, list[Issue]]:
    """A repo with a root package.json, two packages, one tool and a root lockfile."""
    return run(
        "package.json",
        "package-lock.json",
        "packages/a/package.json",
        "packages/b/package.json",
        "tools/c/package.json",
        texts={"package.json": root_package},
    )


def test_npm_workspaces_mark_members_and_share_the_root_lockfile() -> None:
    """Members get workspace_root and the root lockfile; non-members don't."""
    projects, discovery, _ = workspace_repo(package_json(workspaces=["packages/*"]))
    assert by_id(projects, "node:packages/a").workspace_root == "."
    assert by_id(projects, "node:packages/a").lockfiles == ["package-lock.json"]
    assert by_id(projects, "node:tools/c").workspace_root is None
    assert by_id(projects, "node:tools/c").lockfiles == []
    assert by_id(projects, "node:.").lockfiles == ["package-lock.json"]
    assert (discovery.monorepo, discovery.monorepo_reason) == (True, "Yes, 4 projects (workspaces)")


def test_yarn_workspaces_object_form() -> None:
    """Yarn's {"workspaces": {"packages": [...]}} form works too."""
    projects, _, _ = workspace_repo(package_json(workspaces={"packages": ["tools/*"]}))
    assert by_id(projects, "node:tools/c").workspace_root == "."
    assert by_id(projects, "node:packages/a").workspace_root is None


def test_pnpm_workspace_with_exclusion() -> None:
    """pnpm-workspace.yaml globs; a '!' glob removes a folder."""
    yaml_text = "packages:\n  - 'packages/*'\n  - '!packages/b'\n"
    projects, discovery, _ = run(
        "package.json",
        "pnpm-workspace.yaml",
        "pnpm-lock.yaml",
        "packages/a/package.json",
        "packages/b/package.json",
        texts={"package.json": package_json(), "pnpm-workspace.yaml": yaml_text},
    )
    assert by_id(projects, "node:packages/a").lockfiles == ["pnpm-lock.yaml"]
    assert by_id(projects, "node:packages/b").workspace_root is None
    assert any(e.path == "pnpm-workspace.yaml" and e.action == "used" for e in discovery.log)


def test_lerna_defaults_to_packages_folder() -> None:
    """lerna.json without 'packages' means packages/*."""
    projects, discovery, _ = run(
        "package.json",
        "lerna.json",
        "packages/a/package.json",
        texts={"package.json": package_json(), "lerna.json": "{}"},
    )
    assert by_id(projects, "node:packages/a").workspace_root == "."
    assert discovery.monorepo_reason == "Yes, 2 projects (workspaces)"


def test_nested_workspace_wins_over_outer_one() -> None:
    """A member of a nested workspace uses the nested (deepest) workspace's lockfile."""
    projects, _, _ = run(
        "package.json",
        "package-lock.json",
        "apps/package.json",
        "apps/yarn.lock",
        "apps/site/package.json",
        texts={
            "package.json": package_json(workspaces=["apps"]),
            "apps/package.json": package_json(workspaces=["site"]),
        },
    )
    site = by_id(projects, "node:apps/site")
    assert (site.workspace_root, site.lockfiles) == ("apps", ["apps/yarn.lock"])
    assert by_id(projects, "node:apps").workspace_root == "."


def test_unreadable_workspace_config_is_an_issue_not_a_crash() -> None:
    """Broken JSON in package.json → WORKSPACE_CONFIG_UNREADABLE; discovery carries on."""
    projects, discovery, issues = workspace_repo("{ not json")
    assert [issue.code for issue in issues] == ["WORKSPACE_CONFIG_UNREADABLE"]
    assert all(project.workspace_root is None for project in projects)
    assert discovery.monorepo_reason == "Yes, 4 projects"


@pytest.mark.parametrize(
    "text",
    [package_json(), package_json(workspaces="packages/*"), "[1, 2]"],
)
def test_package_json_without_a_workspace_list_is_not_a_workspace(text: str) -> None:
    """No 'workspaces', a non-list value, or a non-object file → no workspace."""
    projects, discovery, issues = workspace_repo(text)
    assert all(project.workspace_root is None for project in projects)
    assert issues == []
    assert "(workspaces)" not in discovery.monorepo_reason


def test_pnpm_workspace_without_packages_is_logged() -> None:
    """A pnpm-workspace.yaml with no package list is skipped with a reason."""
    _, discovery, _ = run(
        "package.json",
        "pnpm-workspace.yaml",
        texts={"package.json": package_json(), "pnpm-workspace.yaml": "other: 1\n"},
    )
    entry = next(e for e in discovery.log if e.path == "pnpm-workspace.yaml")
    assert entry.reason == "workspace config with no package list"


def test_workspace_config_that_was_not_downloaded_is_logged() -> None:
    """lerna.json missing from texts (e.g. download failed) is logged as not read."""
    _, discovery, _ = run("package.json", "lerna.json", texts={"package.json": package_json()})
    entry = next(e for e in discovery.log if e.path == "lerna.json")
    assert entry.reason == "workspace config that could not be read"


def test_workspace_files_lists_only_what_discovery_must_read() -> None:
    """package.json, pnpm-workspace.yaml and lerna.json outside ignored folders."""
    tree = make_tree(
        "package.json", "lerna.json", "pnpm-workspace.yaml", "web/package.json",
        "node_modules/x/package.json", "requirements.txt", "web/index.js",
    )  # fmt: skip
    paths = [entry.path for entry in workspace_files(tree, AnalysisConfig())]
    assert paths == ["package.json", "lerna.json", "pnpm-workspace.yaml", "web/package.json"]


def test_workspace_files_is_empty_when_only_python_is_wanted() -> None:
    """The Python-only filter needs no Node workspace files."""
    tree = make_tree("package.json", "requirements.txt")
    assert workspace_files(tree, AnalysisConfig(ecosystem="python")) == []


def test_workspace_files_includes_folders_above_the_subfolder() -> None:
    """With a subfolder, workspace configs above it are read too, but not its siblings."""
    tree = make_tree("package.json", "packages/a/package.json", "packages/b/package.json")
    config = AnalysisConfig(subfolder="packages/a")
    paths = [entry.path for entry in workspace_files(tree, config)]
    assert paths == ["package.json", "packages/a/package.json"]


# --- source files -----------------------------------------------------------------------------


def test_source_files_go_to_the_nearest_project_of_their_ecosystem() -> None:
    """Python files go to the nearest Python project, JS/TS files to the nearest Node one."""
    projects, _, _ = run(
        "requirements.txt",
        "backend/pyproject.toml",
        "backend/app/main.py",
        "frontend/package.json",
        "frontend/src/index.ts",
        "frontend/scripts/build.py",
        "notebooks/explore.ipynb",
    )
    assert by_id(projects, "python:backend").source_files == ["backend/app/main.py"]
    assert by_id(projects, "node:frontend").source_files == ["frontend/src/index.ts"]
    assert by_id(projects, "python:.").source_files == [
        "frontend/scripts/build.py",
        "notebooks/explore.ipynb",
    ]


def test_loose_source_files_make_a_no_manifest_project_at_the_root() -> None:
    """Code with no manifest above it → one '(no manifest)' project per ecosystem at the root."""
    projects, _, _ = run("scripts/a.py", "tools/b.py", "web/app.js")
    assert ids(projects) == ["node:.", "python:."]
    python = by_id(projects, "python:.")
    assert python.has_manifest is False
    assert python.source_files == ["scripts/a.py", "tools/b.py"]


def test_loose_project_sits_at_the_subfolder_root() -> None:
    """With a subfolder option, the '(no manifest)' project is at that subfolder."""
    projects, _, _ = run("scripts/a.py", "other/b.py", config=AnalysisConfig(subfolder="scripts"))
    assert ids(projects) == ["python:scripts"]


def test_test_files_are_tagged_by_default() -> None:
    """include_tests on (default): test files are scanned and listed in test_files."""
    projects, _, _ = run("requirements.txt", "app.py", "tests/test_app.py")
    assert projects[0].source_files == ["app.py", "tests/test_app.py"]
    assert projects[0].test_files == ["tests/test_app.py"]


def test_test_files_are_excluded_when_include_tests_is_off() -> None:
    """include_tests off: test files are skipped (and logged), not counted."""
    config = AnalysisConfig(include_tests=False)
    projects, discovery, _ = run("requirements.txt", "app.py", "tests/test_app.py", config=config)
    assert projects[0].source_files == ["app.py"]
    assert projects[0].source_files_total == 1
    entry = next(e for e in discovery.log if e.path == "tests/test_app.py")
    assert entry.reason == "test file (include_tests is off)"


def test_sources_are_skipped_when_imports_are_off() -> None:
    """analyze_imports off: no source file is selected or counted; each is logged as skipped,
    and loose sources make no '(no manifest)' project."""
    config = AnalysisConfig(analyze_imports=False)
    projects, discovery, issues = run("requirements.txt", "app.py", "web/x.js", config=config)
    assert [(p.id, p.source_files, p.source_files_total) for p in projects] == [("python:.", [], 0)]
    entry = next(e for e in discovery.log if e.path == "app.py")
    assert entry.reason == "source file (analyze_imports is off)"
    assert issues == []


def test_source_cap_picks_non_test_then_shallow_then_alphabetical() -> None:
    """The cap keeps a deterministic choice and reports 'Scanned N of M'."""
    config = AnalysisConfig(max_source_files=3)
    projects, discovery, issues = run(
        "requirements.txt", "z.py", "a/b/c.py", "tests/test_a.py", "a/x.py", "b.py",
        config=config,
    )  # fmt: skip
    assert projects[0].source_files == ["a/x.py", "b.py", "z.py"]
    assert (discovery.source_files_selected, discovery.source_files_total) == (3, 5)
    assert [issue.code for issue in issues] == ["SOURCE_CAP_REACHED"]
    capped = sorted(e.path for e in discovery.log if e.reason.startswith("source-file cap"))
    assert capped == ["a/b/c.py", "tests/test_a.py"]


def test_cap_is_shared_across_projects() -> None:
    """One cap for the whole run (shallower files win, whichever project they are in)."""
    config = AnalysisConfig(max_source_files=2)
    projects, _, _ = run(
        "api/requirements.txt", "api/main.py", "api/deep/x/y.py",
        "web/package.json", "web/index.js",
        config=config,
    )  # fmt: skip
    assert by_id(projects, "python:api").source_files == ["api/main.py"]
    assert by_id(projects, "python:api").source_files_total == 2
    assert by_id(projects, "node:web").source_files == ["web/index.js"]


def test_oversized_source_file_is_skipped_with_an_issue() -> None:
    """A source file over the size cap is counted, not selected, and reported."""
    config = AnalysisConfig(max_file_size_mb=0.001)  # 1,048 bytes
    projects, _, issues = run(
        "requirements.txt", "big.py", "small.py", config=config, sizes={"big.py": 5000}
    )
    assert projects[0].source_files == ["small.py"]
    assert projects[0].source_files_total == 2
    assert [(issue.code, issue.file) for issue in issues] == [("FILE_TOO_LARGE", "big.py")]


# --- Docker files -----------------------------------------------------------------------------


def test_docker_files_attach_to_the_nearest_project() -> None:
    """A Dockerfile goes to the project in its folder or the closest folder above it."""
    projects, discovery, _ = run(
        "requirements.txt", "Dockerfile", "api/package.json", "api/deploy/Dockerfile.prod"
    )
    assert by_id(projects, "python:.").docker_files == ["Dockerfile"]
    assert by_id(projects, "node:api").docker_files == ["api/deploy/Dockerfile.prod"]
    assert discovery.repo_docker_files == []


def test_docker_file_in_a_mixed_folder_attaches_to_both_projects() -> None:
    """Decision 7: a folder with a Python and a Node project gives the Dockerfile to both."""
    projects, _, _ = run("package.json", "requirements.txt", "Dockerfile")
    assert [p.docker_files for p in projects] == [["Dockerfile"], ["Dockerfile"]]


def test_docker_file_with_no_project_above_is_repo_level() -> None:
    """A compose file at the root of a repo whose only project is in a subfolder."""
    projects, discovery, _ = run("backend/requirements.txt", "docker-compose.yml")
    assert projects[0].docker_files == []
    assert discovery.repo_docker_files == ["docker-compose.yml"]


# --- unsupported files ------------------------------------------------------------------------


def test_unsupported_files_are_listed_as_found_but_not_analyzed() -> None:
    """bun.lockb, environment.yml, .vue and .svelte files are listed with a reason."""
    _, discovery, _ = run(
        "package.json", "bun.lockb", "environment.yml", "src/App.vue", "src/Nav.svelte"
    )
    listed = [(item.path, item.reason) for item in discovery.not_analyzed]
    assert listed == [
        ("bun.lockb", "Bun lockfile (binary): format not supported yet"),
        ("environment.yml", "conda environment file: format not supported yet"),
        ("src/App.vue", "Vue component: format not supported yet"),
        ("src/Nav.svelte", "Svelte component: format not supported yet"),
    ]


# --- filters ----------------------------------------------------------------------------------


def test_ecosystem_filter_drops_the_other_ecosystem() -> None:
    """ecosystem=python: Node manifests, lockfiles and sources are skipped and logged."""
    config = AnalysisConfig(ecosystem="python")
    projects, discovery, _ = run(
        "requirements.txt", "app.py", "web/package.json", "web/yarn.lock", "web/app.js",
        config=config,
    )  # fmt: skip
    assert ids(projects) == ["python:."]
    filtered = sorted(e.path for e in discovery.log if e.reason == "ecosystem filter (Python only)")
    assert filtered == ["web/app.js", "web/package.json", "web/yarn.lock"]


def test_ecosystem_filter_that_removes_everything_is_unsupported() -> None:
    """A Node-only repo analyzed as Python → UnsupportedRepo whose hint names the filter."""
    with pytest.raises(UnsupportedRepo) as caught:
        run("package.json", "index.js", config=AnalysisConfig(ecosystem="python"))
    assert "ecosystem 'python'" in caught.value.hint


def test_subfolder_filter_keeps_only_that_folder() -> None:
    """subfolder=backend: only backend's projects; the rest is one 'outside' log line."""
    config = AnalysisConfig(subfolder="backend")
    projects, discovery, _ = run(
        "requirements.txt", "backend/pyproject.toml", "backend/app.py", "web/package.json",
        config=config,
    )  # fmt: skip
    assert ids(projects) == ["python:backend"]
    outside = next(e for e in discovery.log if e.path == "(outside subfolder)")
    assert outside.files == 2


def test_missing_subfolder_is_invalid_config() -> None:
    """Decision 3: a subfolder that does not exist → InvalidConfig (400)."""
    with pytest.raises(InvalidConfig, match="does not exist"):
        run("requirements.txt", config=AnalysisConfig(subfolder="nope"))


def test_subfolder_workspace_member_keeps_the_shared_root_lockfile() -> None:
    """Decision 4: analyzing just packages/a still finds its workspace and root lockfile."""
    config = AnalysisConfig(subfolder="packages/a")
    projects, discovery, _ = run(
        "package.json", "package-lock.json", "packages/a/package.json", "packages/b/package.json",
        config=config,
        texts={"package.json": package_json(workspaces=["packages/*"])},
    )  # fmt: skip
    assert ids(projects) == ["node:packages/a"]
    assert projects[0].workspace_root == "."
    assert projects[0].lockfiles == ["package-lock.json"]
    shared = next(e for e in discovery.log if e.path == "package-lock.json")
    assert shared.reason == "shared lockfile of the workspace in '.'"
    outside = next(e for e in discovery.log if e.path == "(outside subfolder)")
    assert outside.files == 2  # package.json and packages/b/package.json


# --- whole-run behaviour ----------------------------------------------------------------------


def test_repo_without_python_or_node_is_unsupported() -> None:
    """A Go-only repo → UnsupportedRepo with the default hint (no filters were used)."""
    with pytest.raises(UnsupportedRepo) as caught:
        run("go.mod", "main.go", "README.md")
    assert caught.value.hint == "Only Python and Node.js / JavaScript projects are supported."


def test_folders_and_submodules_in_the_tree_are_ignored() -> None:
    """Only 'blob' (file) entries are examined."""
    tree = Tree(
        [
            TreeEntry("requirements.txt", "blob", SMALL),
            TreeEntry("src", "tree", None),
            TreeEntry("vendor-lib", "commit", None),
        ],
        False,
    )
    projects, discovery, _ = discover(tree, AnalysisConfig(), {})
    assert ids(projects) == ["python:."]
    assert discovery.files_total == 1


def test_counts_add_up() -> None:
    """Used + skipped + other files = every file in the tree."""
    _, discovery, _ = run(
        "requirements.txt", "app.py", "README.md", "logo.png", "node_modules/x/index.js",
        "bun.lock",
    )  # fmt: skip
    assert (discovery.files_used, discovery.files_skipped, discovery.files_other) == (2, 2, 2)
    total = discovery.files_used + discovery.files_skipped + discovery.files_other
    assert total == discovery.files_total == 6


def test_result_does_not_depend_on_tree_order() -> None:
    """Deterministic: a shuffled file list gives exactly the same result."""
    paths = [
        "package.json", "package-lock.json", "packages/a/package.json", "packages/a/x.js",
        "api/requirements.txt", "api/main.py", "api/tests/test_main.py", "Dockerfile",
        "docs/App.vue",
    ]  # fmt: skip
    texts = {"package.json": package_json(workspaces=["packages/*"])}
    expected = run(*paths, texts=texts)
    shuffled = paths[:]
    random.Random(7).shuffle(shuffled)
    assert run(*shuffled, texts=texts) == expected


def test_subfolder_without_projects_is_unsupported_with_a_hint() -> None:
    """A subfolder with only docs → UnsupportedRepo whose hint names the subfolder."""
    with pytest.raises(UnsupportedRepo) as caught:
        run("requirements.txt", "docs/index.md", config=AnalysisConfig(subfolder="docs"))
    assert "subfolder 'docs'" in caught.value.hint


def test_texts_of_other_files_are_not_read_as_workspace_configs() -> None:
    """Only package.json / pnpm-workspace.yaml / lerna.json texts are used for workspaces."""
    projects, _, issues = run(
        "package.json", "packages/a/package.json", texts={"notes.yaml": "packages: ['*']\n"}
    )
    assert all(project.workspace_root is None for project in projects)
    assert issues == []
