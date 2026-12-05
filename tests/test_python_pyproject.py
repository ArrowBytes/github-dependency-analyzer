"""Tests for the pyproject.toml parser: PEP 621, PEP 735, build-system, Poetry, uv (spec 5.5)."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers import python_pyproject

FIXTURES = Path(__file__).parent / "fixtures" / "python"
PROJECT = Project(id="python:.", path=".", ecosystem="python")


def parse_fixture(name: str) -> tuple[list[Evidence], list[Issue]]:
    """Parse one sample file from fixtures/python/ as the root pyproject.toml."""
    return python_pyproject.parse("pyproject.toml", (FIXTURES / name).read_text(), PROJECT)


def summary(evidence: list[Evidence]) -> list[tuple[str, str, str, str]]:
    """(name, spec, scope, source_type) for each evidence item."""
    return [(e.raw_name, e.version_spec, e.scope, e.source_type) for e in evidence]


# --- PEP 621 / PEP 735 / build-system / uv ----------------------------------------------------


@pytest.fixture(scope="module")
def pep621() -> tuple[list[Evidence], list[Issue]]:
    """The parsed PEP 621 sample."""
    return parse_fixture("pyproject-pep621.toml")


def test_every_standard_section_is_read(pep621) -> None:
    """Runtime deps, extras by group name, PEP 735 groups, build requirements, uv dev deps."""
    assert summary(pep621[0]) == [
        ("requests", "<3,>=2.31", "runtime", "pyproject"),
        ("click", "==8.1.7", "runtime", "pyproject"),
        ("tomli", ">=2.0", "runtime", "pyproject"),
        ("mylib", "", "runtime", "pyproject"),
        ("ruff", ">=0.5", "dev", "pyproject"),
        ("pytest", ">=8", "test", "pyproject"),
        ("pytest-cov", "", "test", "pyproject"),
        ("pysocks", "", "optional", "pyproject"),
        ("mypy", ">=1.10", "dev", "pyproject"),
        ("hypothesis", "", "test", "pyproject"),
        ("twine", "", "dev", "pyproject"),
        ("hatchling", ">=1.25", "build", "pyproject"),
        ("hatch-vcs", "", "build", "pyproject"),
        ("ipython", "", "dev", "uv"),
    ]


def test_pep508_details_are_kept(pep621) -> None:
    """Extras, markers and git URLs inside PEP 508 strings."""
    found = {e.raw_name: e for e in pep621[0]}
    assert found["requests"].extras == ["socks"]
    assert found["tomli"].marker == 'python_version < "3.11"'
    assert (found["mylib"].tags, found["mylib"].ref) == (["git", "git-branch"], "main")


def test_list_entries_find_their_own_line(pep621) -> None:
    """Each entry's line text contains the entry; groups with the same name stay apart."""
    for item in pep621[0]:
        assert item.raw_name in item.line_text.lower()
    found = {(e.raw_name, e.scope): e.line for e in pep621[0]}
    assert found[("pytest", "test")] == 19  # [project.optional-dependencies] test
    assert found[("hypothesis", "test")] == 24  # [dependency-groups] test


def test_invalid_pep508_entry_is_an_issue(pep621) -> None:
    """A bad string is reported with its line; the rest of the file is read."""
    assert [(i.code, i.file) for i in pep621[1]] == [("MALFORMED_LINE", "pyproject.toml")]
    assert "Line 14" in pep621[1][0].message


# --- Poetry -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def poetry() -> tuple[list[Evidence], list[Issue]]:
    """The parsed Poetry sample."""
    return parse_fixture("pyproject-poetry.toml")


def test_poetry_versions_and_groups(poetry) -> None:
    """'^'/'~' become ranges, 'python' is skipped, groups get scopes by name (default dev)."""
    assert summary(poetry[0]) == [
        ("requests", "<3.0,>=2.31", "runtime", "poetry"),
        ("flask", "<3.1,>=3.0", "runtime", "poetry"),
        ("uvicorn", ">=0.30", "optional", "poetry"),
        ("mylib", "", "runtime", "poetry"),
        ("devkit", "", "runtime", "poetry"),
        ("shared", "", "runtime", "poetry"),
        ("numpy", "<2.0,>=1.26", "runtime", "poetry"),
        ("numpy", "<2.0,>=1.24", "runtime", "poetry"),
        ("black", "==24.4.2", "dev", "poetry"),
        ("pytest", "<9.0,>=8.0", "test", "poetry"),
        ("mypy", "", "dev", "poetry"),
    ]


def test_poetry_table_forms(poetry) -> None:
    """extras, git rev (commit) vs branch, path + develop; the project's own path is skipped."""
    found = {e.raw_name: e for e in poetry[0]}
    assert found["flask"].extras == ["async"]
    assert found["mylib"].tags == ["git", "git-commit"]
    assert (found["devkit"].tags, found["devkit"].ref) == (["git", "git-branch"], "main")
    assert (found["shared"].tags, found["shared"].location) == (["local", "editable"], "../shared")
    assert "poetry-demo" not in found
    assert found["requests"].line_text == 'requests = "^2.31"'


def test_poetry_unconvertible_version_is_an_issue(poetry) -> None:
    """'1.0 || 2.0' can't be written as one PEP 440 range."""
    assert [(i.code, "weird" in i.message) for i in poetry[1]] == [("MALFORMED_ENTRY", True)]


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        (
            '[tool.poetry.dependencies]\npkg = {git = "https://g.org/a/pkg.git", tag = "v1"}\n',
            ["git", "git-branch"],
        ),
        ('[tool.poetry.dependencies]\npkg = {url = "https://e.org/pkg-1.0.tar.gz"}\n', ["url"]),
    ],
)
def test_poetry_git_tags_and_urls(toml: str, expected: list[str]) -> None:
    """A git tag can move like a branch (owner decision 6); url entries are URL dependencies."""
    evidence, _ = python_pyproject.parse("pyproject.toml", toml, PROJECT)
    assert evidence[0].tags == expected


def test_poetry_entry_of_wrong_type_is_an_issue() -> None:
    """A number instead of a version string → MALFORMED_ENTRY."""
    _, issues = python_pyproject.parse(
        "pyproject.toml", "[tool.poetry.dependencies]\npkg = 5\n", PROJECT
    )
    assert [issue.code for issue in issues] == ["MALFORMED_ENTRY"]


# --- dynamic, PDM, broken and odd files -------------------------------------------------------


def test_dynamic_dependencies_are_an_info_issue() -> None:
    """dynamic = ["dependencies"] → info issue that names the file setuptools reads (decision 9)."""
    evidence, issues = parse_fixture("pyproject-dynamic.toml")
    assert evidence == []
    assert [(i.code, i.severity) for i in issues] == [("DYNAMIC_DEPENDENCIES", "info")]
    assert "requirements.in" in issues[0].hint


def test_dynamic_without_dependencies_is_fine() -> None:
    """dynamic = ["version"] alone is no problem."""
    text = '[project]\nname = "x"\ndynamic = ["version"]\ndependencies = ["a"]\n'
    assert python_pyproject.parse("pyproject.toml", text, PROJECT)[1] == []


def test_dynamic_file_as_text() -> None:
    """[tool.setuptools.dynamic] file may be a single string."""
    text = (
        '[project]\ndynamic = ["dependencies"]\n'
        '[tool.setuptools.dynamic]\ndependencies = {file = "reqs.txt"}\n'
    )
    _, issues = python_pyproject.parse("pyproject.toml", text, PROJECT)
    assert "reqs.txt" in issues[0].hint


def test_pdm_dev_dependencies_are_found_but_not_analyzed() -> None:
    """The PEP 621 part of a PDM project is read; [tool.pdm.dev-dependencies] is listed."""
    evidence, issues = parse_fixture("pyproject-pdm.toml")
    assert summary(evidence) == [("httpx", ">=0.27", "runtime", "pyproject")]
    text = (FIXTURES / "pyproject-pdm.toml").read_text()
    listed = python_pyproject.find_not_analyzed("pyproject.toml", text)
    assert [(item.path, item.reason.startswith("PDM")) for item in listed] == [
        ("pyproject.toml", True)
    ]


def test_not_analyzed_is_empty_for_other_files() -> None:
    """No PDM section, or a broken file → nothing listed."""
    assert python_pyproject.find_not_analyzed("pyproject.toml", "[project]\n") == []
    assert python_pyproject.find_not_analyzed("pyproject.toml", "[broken") == []


def test_broken_toml_is_an_issue_not_a_crash() -> None:
    """Invalid TOML → MALFORMED_FILE."""
    evidence, issues = parse_fixture("broken/pyproject.toml")
    assert evidence == []
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]


@pytest.mark.parametrize(
    "text",
    [
        "",
        'project = "not a table"\n',
        "[project]\ndependencies = 5\n",
        "[project]\ndependencies = [1, 2]\noptional-dependencies = [1]\n",
        "[tool]\npoetry = 3\n",
        '[dependency-groups]\ndev = "x"\n',
    ],
)
def test_odd_shapes_are_ignored_quietly(text: str) -> None:
    """Values of unexpected types are skipped without crashing."""
    assert python_pyproject.parse("pyproject.toml", text, PROJECT) == ([], [])


def test_dependency_group_entries_are_tagged_group() -> None:
    """PEP 735 groups and Poetry groups are separate install sets: their entries get the tag
    'group' (so OBS-09 doesn't call a package listed in two groups a duplicate); [project]
    dependencies, extras and Poetry's main / dev-dependencies sections don't."""
    toml = (
        '[project]\ndependencies = ["a"]\n'
        '[project.optional-dependencies]\nx = ["b"]\n'
        '[dependency-groups]\ntests = ["c"]\ntyping = ["c"]\n'
        '[tool.poetry.dependencies]\nd = "^1"\n'
        '[tool.poetry.dev-dependencies]\ne = "^1"\n'
        '[tool.poetry.group.lint.dependencies]\nf = "^1"\n'
    )
    evidence, _ = python_pyproject.parse("pyproject.toml", toml, PROJECT)
    tagged = [(item.raw_name, "group" in item.tags) for item in evidence]
    assert sorted(tagged) == [
        ("a", False), ("b", False), ("c", True), ("c", True), ("d", False), ("e", False),
        ("f", True),
    ]  # fmt: skip
