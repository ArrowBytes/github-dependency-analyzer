"""Tests for the requirements.txt parser (M1 rules: plain lines, comments, bad lines → issues)."""

import pytest

from analyzer.models import Project
from analyzer.parsers.python_requirements import parse, strip_comment

PROJECT = Project(id="python:.", path=".", ecosystem="python")


def parse_text(text: str):
    """Parse text as the root requirements.txt of PROJECT."""
    return parse("requirements.txt", text, PROJECT)


@pytest.mark.parametrize(
    ("line", "name", "spec"),
    [
        ("flask", "flask", ""),
        ("Flask==3.1.3", "Flask", "==3.1.3"),
        ("requests>=2.31,<3", "requests", "<3,>=2.31"),
        ("requests[security]>=2.0", "requests", ">=2.0"),
        ('numpy>=1.26 ; python_version >= "3.11"', "numpy", ">=1.26"),
        ("django ~= 5.0", "django", "~=5.0"),
        ("python_dotenv", "python_dotenv", ""),
    ],
)
def test_requirement_lines_become_evidence(line: str, name: str, spec: str) -> None:
    """Each valid line gives one 'declared' Evidence with the raw name and version spec."""
    evidence, issues = parse_text(line)
    assert issues == []
    assert len(evidence) == 1
    assert (evidence[0].raw_name, evidence[0].version_spec) == (name, spec)
    assert evidence[0].kind == "declared"
    assert evidence[0].scope == "runtime"


def test_line_numbers_and_text_are_kept() -> None:
    """Evidence remembers the 1-based line number, the line text and the project."""
    evidence, _ = parse_text("# header\n\nflask==3.1.3  # web\nrequests\n")
    assert [(e.raw_name, e.line) for e in evidence] == [("flask", 3), ("requests", 4)]
    assert evidence[0].line_text == "flask==3.1.3  # web"
    assert evidence[0].project_id == "python:."
    assert evidence[0].file_path == "requirements.txt"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("flask  # comment", "flask"),
        ("# whole line", ""),
        ("pkg @ git+https://x.org/r.git#egg=pkg", "pkg @ git+https://x.org/r.git#egg=pkg"),
        ("   ", ""),
    ],
)
def test_strip_comment(line: str, expected: str) -> None:
    """Comments are removed, but a '#' inside a URL is kept."""
    assert strip_comment(line) == expected


def test_pip_option_lines_become_issues() -> None:
    """Lines like '-r other.txt' are skipped with an info issue (handled fully in M4)."""
    evidence, issues = parse_text("-r dev.txt\n--index-url https://x.org\nflask")
    assert [e.raw_name for e in evidence] == ["flask"]
    assert [issue.code for issue in issues] == ["UNSUPPORTED_LINE", "UNSUPPORTED_LINE"]
    assert "Line 1" in issues[0].message


def test_malformed_line_becomes_issue_not_crash() -> None:
    """An invalid line gives a warning issue and the rest of the file is still read."""
    evidence, issues = parse_text("flask\nthis is not valid!!\nrequests")
    assert [e.raw_name for e in evidence] == ["flask", "requests"]
    assert len(issues) == 1
    assert issues[0].code == "MALFORMED_LINE"
    assert issues[0].severity == "warning"
    assert "Line 2" in issues[0].message


@pytest.mark.parametrize("text", ["", "\n\n", "\x00\x01garbage", "=== >< !!", "[[[", "a==1==2"])
def test_garbage_never_raises(text: str) -> None:
    """Any text, however broken, returns lists instead of raising."""
    evidence, issues = parse_text(text)
    assert isinstance(evidence, list)
    assert isinstance(issues, list)
