"""Tests for the Pipfile and Pipfile.lock parsers, using the sample files in fixtures/python/."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers import python_locks, python_pipfile

FIXTURES = Path(__file__).parent / "fixtures" / "python"
PROJECT = Project(id="python:.", path=".", ecosystem="python")


def by_name(evidence: list[Evidence]) -> dict[str, Evidence]:
    """Evidence keyed by raw package name."""
    return {item.raw_name: item for item in evidence}


@pytest.fixture(scope="module")
def pipfile() -> tuple[dict[str, Evidence], list]:
    """The parsed fixture Pipfile."""
    evidence, issues = python_pipfile.parse("Pipfile", (FIXTURES / "Pipfile").read_text(), PROJECT)
    return by_name(evidence), issues


# --- Pipfile ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "spec", "scope"),
    [
        ("flask", "", "runtime"),  # "*" → no constraint (unbounded)
        ("requests", ">=2.31", "runtime"),
        ("django", "==5.0.4", "runtime"),
        ("oldpkg", ">=1.0", "runtime"),
        ("pytest", ">=8", "dev"),
        ("black", "==24.4.2", "dev"),  # a bare version means exactly that version
    ],
)
def test_pipfile_versions_and_sections(pipfile, name: str, spec: str, scope: str) -> None:
    """[packages] → runtime, [dev-packages] → dev; specs become standard Python form."""
    item = pipfile[0][name]
    assert (item.version_spec, item.scope, item.kind, item.source_type) == (
        spec,
        scope,
        "declared",
        "pipfile",
    )


def test_pipfile_table_forms(pipfile) -> None:
    """extras, markers, git (+ref), path and editable are all recorded."""
    found = pipfile[0]
    assert found["requests"].extras == ["socks"]
    assert found["oldpkg"].marker == "python_version < '3.12'"
    assert found["mylib"].tags == ["git", "git-commit"]
    assert found["mylib"].ref == "0123456789abcdef0123456789abcdef01234567"
    assert found["devkit"].tags == ["git", "git-branch"]
    assert (found["shared"].tags, found["shared"].location) == (
        ["local", "editable"],
        "./libs/shared",
    )


def test_pipfile_skips_the_project_itself_and_reports_bad_versions(pipfile) -> None:
    """{path = "."} is the project installing itself; an invalid version is an issue."""
    found, issues = pipfile
    assert "myproject" not in found
    assert "badpkg" not in found
    assert [(issue.code, issue.file) for issue in issues] == [("MALFORMED_ENTRY", "Pipfile")]


def test_pipfile_line_numbers_point_at_the_entry(pipfile) -> None:
    """Line numbers come from a text search inside the right section."""
    text_lines = (FIXTURES / "Pipfile").read_text().splitlines()
    for item in pipfile[0].values():
        assert text_lines[item.line - 1].strip() == item.line_text
        assert item.line_text.startswith(item.raw_name)


def test_same_name_in_both_sections_gets_each_line() -> None:
    """The section header narrows the search, so each entry finds its own line."""
    text = '[packages]\npytest = "*"\n\n[dev-packages]\npytest = ">=8"\n'
    evidence, _ = python_pipfile.parse("Pipfile", text, PROJECT)
    assert [(e.scope, e.line) for e in evidence] == [("runtime", 2), ("dev", 5)]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ((FIXTURES / "broken" / "Pipfile").read_text(), "MALFORMED_FILE"),
        ("[packages]\nweird = 5\n", "MALFORMED_ENTRY"),
    ],
)
def test_bad_pipfiles_are_issues_not_crashes(text: str, code: str) -> None:
    """Broken TOML or an entry of the wrong type → an issue, never an exception."""
    evidence, issues = python_pipfile.parse("Pipfile", text, PROJECT)
    assert evidence == []
    assert [issue.code for issue in issues] == [code]


def test_pipfile_with_odd_sections_is_ignored_quietly() -> None:
    """A section that isn't a table, or a file with no sections, gives nothing."""
    assert python_pipfile.parse("Pipfile", 'packages = "x"\n', PROJECT) == ([], [])
    assert python_pipfile.parse("Pipfile", "", PROJECT) == ([], [])


def test_pipfile_file_entry_is_a_url() -> None:
    """{file = "https://..."} is a URL dependency."""
    text = '[packages]\npkg = {file = "https://example.org/pkg-1.0.tar.gz"}\n'
    evidence, _ = python_pipfile.parse("Pipfile", text, PROJECT)
    assert evidence[0].tags == ["url"]


# --- Pipfile.lock -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pipfile_lock() -> dict[str, Evidence]:
    """The parsed fixture Pipfile.lock."""
    text = (FIXTURES / "Pipfile.lock").read_text()
    evidence, issues = python_locks.parse_pipfile_lock("Pipfile.lock", text, PROJECT)
    assert issues == []
    return by_name(evidence)


def test_every_lock_entry_is_resolved_evidence(pipfile_lock) -> None:
    """All entries (direct and transitive) are kept; the reconciler sorts them out later."""
    assert sorted(pipfile_lock) == ["flask", "mylib", "pytest", "shared", "werkzeug"]
    flask = pipfile_lock["flask"]
    assert (flask.kind, flask.version_spec, flask.scope, flask.tags) == (
        "resolved",
        "==3.1.3",
        "runtime",
        ["lock-entry"],
    )
    assert flask.marker == "python_version >= '3.9'"
    assert pipfile_lock["pytest"].scope == "dev"


def test_lock_entries_from_git_and_paths(pipfile_lock) -> None:
    """A git entry records its commit; a path entry is local."""
    assert pipfile_lock["mylib"].tags == ["lock-entry", "git", "git-commit"]
    assert pipfile_lock["shared"].tags == ["lock-entry", "local"]


def test_lock_line_numbers_point_at_the_entry(pipfile_lock) -> None:
    """'"flask": {' is found inside the "default" block."""
    assert pipfile_lock["flask"].line_text == '"flask": {'
    assert pipfile_lock["pytest"].line_text == '"pytest": {'


@pytest.mark.parametrize(
    "text",
    [(FIXTURES / "broken" / "Pipfile.lock").read_text(), "[1, 2]"],
)
def test_bad_lockfiles_are_issues_not_crashes(text: str) -> None:
    """Broken JSON or a non-object file → MALFORMED_FILE."""
    evidence, issues = python_locks.parse_pipfile_lock("Pipfile.lock", text, PROJECT)
    assert evidence == []
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]


def test_odd_lock_entries_are_skipped() -> None:
    """A section that isn't an object, or an entry that isn't one, is skipped."""
    text = '{"default": [1], "develop": {"x": "==1.0", "y": {"file": "https://e.org/y-1.0.zip"}}}'
    evidence, issues = python_locks.parse_pipfile_lock("Pipfile.lock", text, PROJECT)
    assert [(e.raw_name, e.tags) for e in evidence] == [("y", ["lock-entry", "url"])]
    assert issues == []
