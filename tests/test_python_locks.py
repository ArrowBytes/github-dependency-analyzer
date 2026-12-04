"""Tests for the poetry.lock and uv.lock parsers (Pipfile.lock: test_python_pipfile.py)."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers import python_locks

FIXTURES = Path(__file__).parent / "fixtures" / "python"
PROJECT = Project(id="python:.", path=".", ecosystem="python")


def summary(evidence: list[Evidence]) -> list[tuple[str, str, str, list[str]]]:
    """(name, spec, scope, tags) of each lock entry."""
    return [(e.raw_name, e.version_spec, e.scope, e.tags) for e in evidence]


def test_poetry_lock_entries() -> None:
    """Every [[package]] → resolved evidence; scope from groups or the old 'category'."""
    text = (FIXTURES / "poetry.lock").read_text()
    evidence, issues = python_locks.parse_poetry_lock("poetry.lock", text, PROJECT)
    assert issues == []
    assert summary(evidence) == [
        ("flask", "==3.0.3", "runtime", ["lock-entry"]),
        ("werkzeug", "==3.0.4", "runtime", ["lock-entry"]),
        ("pytest", "==8.3.3", "dev", ["lock-entry"]),
        ("black", "==24.4.2", "dev", ["lock-entry"]),
        ("numpy", "==1.26.4", "runtime", ["lock-entry"]),
        ("numpy", "==1.24.4", "runtime", ["lock-entry"]),
        ("mylib", "==0.4.0", "runtime", ["lock-entry", "git", "git-commit"]),
        ("shared", "==0.1.0", "runtime", ["lock-entry", "local"]),
    ]
    assert all(e.kind == "resolved" and e.source_type == "poetry-lock" for e in evidence)


def test_poetry_lock_lines_follow_repeated_names() -> None:
    """Two numpy entries get their own 'name = ...' lines; markers are kept."""
    text = (FIXTURES / "poetry.lock").read_text()
    evidence, _ = python_locks.parse_poetry_lock("poetry.lock", text, PROJECT)
    numpy = [e for e in evidence if e.raw_name == "numpy"]
    assert [e.line for e in numpy] == [35, 43]
    assert numpy[1].marker == 'python_version < "3.9"'
    assert all(e.line_text == f'name = "{e.raw_name}"' for e in evidence)


def test_poetry_lock_git_uses_the_resolved_commit() -> None:
    """resolved_reference (a full SHA) wins over the moving 'HEAD' reference."""
    text = (FIXTURES / "poetry.lock").read_text()
    evidence, _ = python_locks.parse_poetry_lock("poetry.lock", text, PROJECT)
    mylib = next(e for e in evidence if e.raw_name == "mylib")
    assert mylib.ref == "0123456789abcdef0123456789abcdef01234567"


def test_poetry_lock_url_source() -> None:
    """[package.source] type = "url" → URL dependency."""
    text = (
        '[[package]]\nname = "w"\nversion = "1.0"\n'
        '[package.source]\ntype = "url"\nurl = "https://e.org/w-1.0.zip"\n'
    )
    evidence, _ = python_locks.parse_poetry_lock("poetry.lock", text, PROJECT)
    assert evidence[0].tags == ["lock-entry", "url"]


def test_poetry_lock_index_source_is_a_normal_package() -> None:
    """A private index ('legacy' source) is still a registry package: no extra tags."""
    text = '[[package]]\nname = "p"\nversion = "1"\n[package.source]\ntype = "legacy"\nurl = "https://i.org"\n'
    evidence, _ = python_locks.parse_poetry_lock("poetry.lock", text, PROJECT)
    assert evidence[0].tags == ["lock-entry"]


def test_uv_lock_entries_skip_the_project_itself() -> None:
    """The virtual '.' package is the project; registry, git, editable and url sources are kept."""
    text = (FIXTURES / "uv.lock").read_text()
    evidence, issues = python_locks.parse_uv_lock("uv.lock", text, PROJECT)
    assert issues == []
    assert summary(evidence) == [
        ("requests", "==2.32.3", "", ["lock-entry"]),
        ("urllib3", "==2.2.3", "", ["lock-entry"]),
        ("mylib", "==0.4.0", "", ["lock-entry", "git", "git-commit"]),
        ("helper", "==0.1.0", "", ["lock-entry", "local"]),
        ("wheelpkg", "==1.0", "", ["lock-entry", "url"]),
    ]
    mylib = evidence[2]
    assert (mylib.location, mylib.ref) == (
        "https://github.com/acme/mylib.git",
        "0123456789abcdef0123456789abcdef01234567",
    )


def test_uv_lock_in_a_subfolder_skips_its_own_project() -> None:
    """For backend/uv.lock, 'editable = "."' is the backend project itself."""
    text = '[[package]]\nname = "api"\nversion = "1"\nsource = { editable = "." }\n'
    project = Project(id="python:backend", path="backend", ecosystem="python")
    assert python_locks.parse_uv_lock("backend/uv.lock", text, project) == ([], [])


@pytest.mark.parametrize("parse", [python_locks.parse_poetry_lock, python_locks.parse_uv_lock])
@pytest.mark.parametrize(
    "text",
    [(FIXTURES / "broken" / "poetry.lock").read_text(), 'package = "x"\n'],
)
def test_bad_toml_lockfiles_are_issues(parse, text: str) -> None:
    """Broken TOML, or 'package' that isn't a list → MALFORMED_FILE."""
    evidence, issues = parse("x.lock", text, PROJECT)
    assert evidence == []
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]


@pytest.mark.parametrize("parse", [python_locks.parse_poetry_lock, python_locks.parse_uv_lock])
def test_odd_package_entries_are_skipped(parse) -> None:
    """Entries without a name, or with an odd source, don't crash the parser."""
    text = '[[package]]\nversion = "1"\n\n[[package]]\nname = "ok"\nsource = "odd"\n'
    evidence, issues = parse("x.lock", text, PROJECT)
    assert [(e.raw_name, e.version_spec, e.line) for e in evidence] == [("ok", "", 5)]
    assert issues == []


def test_missing_name_line_falls_back_to_line_one() -> None:
    """Inline-table packages have no 'name = ' line of their own: best effort is line 1."""
    text = 'package = [{name = "inline", version = "1"}]\n'
    evidence, _ = python_locks.parse_uv_lock("uv.lock", text, PROJECT)
    assert (evidence[0].raw_name, evidence[0].line) == ("inline", 1)
