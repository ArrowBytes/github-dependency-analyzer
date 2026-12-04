"""Tests for the setup.py (ast, never run) and setup.cfg (configparser) parsers."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers import python_setup

FIXTURES = Path(__file__).parent / "fixtures" / "python"
PROJECT = Project(id="python:.", path=".", ecosystem="python")


def summary(evidence: list[Evidence]) -> list[tuple[str, str, str, int]]:
    """(name, spec, scope, line) of each evidence item."""
    return [(e.raw_name, e.version_spec, e.scope, e.line) for e in evidence]


def parse_py(text: str):
    """Parse text as setup.py."""
    return python_setup.parse_setup_py("setup.py", text, PROJECT)


# --- setup.py ---------------------------------------------------------------------------------


def test_setup_py_literals_variables_and_concatenation() -> None:
    """Literal lists, module-level variables and list + list are read (owner decision 5)."""
    text = (FIXTURES / "setup.py").read_text()
    evidence, issues = parse_py(text)
    assert issues == []
    assert summary(evidence) == [
        ("requests", ">=2.31", "runtime", 5),
        ("click", "==8.1.7", "runtime", 6),
        ("rich", "", "runtime", 15),
        ("sphinx", ">=7", "dev", 8),
        ("pytest", ">=8", "test", 18),
        ("pysocks", "", "optional", 19),
        ("win-inet-pton", "", "optional", 19),
        ("pytest-cov", "", "test", 21),
        ("setuptools_scm", "", "build", 22),
    ]
    assert all(e.source_type == "setup-py" for e in evidence)
    assert evidence[6].marker == 'sys_platform == "win32"'


def test_setup_py_is_never_run() -> None:
    """Code with side effects is only read: nothing is imported or executed."""
    text = 'import os\nos.system("exit 1")\nsetup(install_requires=["a"])\n'
    evidence, _ = parse_py(text)
    assert [e.raw_name for e in evidence] == ["a"]


def test_computed_values_are_info_issues() -> None:
    """Values read from files or returned by functions can't be known without running code."""
    evidence, issues = parse_py((FIXTURES / "setup-computed.py").read_text())
    assert [e.raw_name for e in evidence] == ["pytest"]
    assert [(i.code, i.severity) for i in issues] == [
        ("COMPUTED_VALUE", "info"),
        ("COMPUTED_VALUE", "info"),
    ]
    assert "Line 9: install_requires" in issues[0].message


def test_python2_setup_py_is_a_malformed_file() -> None:
    """A syntax error (e.g. Python 2 print) → MALFORMED_FILE with the line."""
    evidence, issues = parse_py((FIXTURES / "setup-py2.py").read_text())
    assert evidence == []
    assert [i.code for i in issues] == ["MALFORMED_FILE"]
    assert "line 3" in issues[0].message


def test_multi_line_string_entries_get_their_own_lines() -> None:
    """A triple-quoted requirement block counts lines; comments in it are skipped."""
    text = (
        'setup(\n    install_requires="""\n        a\n        # note\n        b>=1\n    """,\n)\n'
    )
    assert summary(parse_py(text)[0]) == [("a", "", "runtime", 3), ("b", ">=1", "runtime", 5)]


@pytest.mark.parametrize(
    "text",
    [
        "print('no setup call')\n",
        "",
        "setup(name='x', **kwargs)\n",
    ],
)
def test_files_without_requirements_give_nothing(text: str) -> None:
    """No setup() call, or no requirement keywords → nothing, no issue."""
    assert parse_py(text) == ([], [])


@pytest.mark.parametrize(
    "text",
    [
        "setup(install_requires=[get()])\n",
        "setup(install_requires=5)\n",
        "setup(extras_require=['not', 'a dict'])\n",
        "setup(extras_require={**OTHER})\n",
        "setup(extras_require={1: ['x']})\n",
        "setup(install_requires=[{'a': 'b'}])\n",
        "BASE = ['a']\nsetup(install_requires=BASE + 'b')\n",
    ],
)
def test_unreadable_shapes_are_computed_value_issues(text: str) -> None:
    """Anything that isn't plain text/lists/dicts/known names is 'computed'."""
    evidence, issues = parse_py(text)
    assert evidence == []
    assert [i.code for i in issues] == ["COMPUTED_VALUE"]


def test_setuptools_setup_attribute_and_bad_entries() -> None:
    """setuptools.setup(...) is found; an invalid requirement string is a MALFORMED_LINE."""
    text = "import setuptools\nX: list = ['ok']\nsetuptools.setup(install_requires=X + ['bad!!'])\n"
    evidence, issues = parse_py(text)
    assert [e.raw_name for e in evidence] == ["ok"]
    assert [i.code for i in issues] == ["MALFORMED_LINE"]


def test_annotated_variable_without_value_and_tuple_targets_are_ignored() -> None:
    """'X: list' (no value) and 'a, b = ...' don't define readable variables."""
    text = "X: list\na, b = ['p'], ['q']\nsetup(install_requires=['ok'])\n"
    assert [e.raw_name for e in parse_py(text)[0]] == ["ok"]


# --- setup.cfg --------------------------------------------------------------------------------


def parse_cfg(text: str):
    """Parse text as setup.cfg."""
    return python_setup.parse_setup_cfg("setup.cfg", text, PROJECT)


def test_setup_cfg_options_and_extras() -> None:
    """[options] keys and [options.extras_require] groups, with comments removed."""
    evidence, issues = parse_cfg((FIXTURES / "setup.cfg").read_text())
    assert issues == []
    assert summary(evidence) == [
        ("requests", ">=2.31", "runtime", 8),
        ("click", "==8.1.7", "runtime", 10),
        ("pytest", ">=8", "test", 11),
        ("setuptools_scm", "", "build", 13),
        ("ruff", "", "dev", 17),
        ("pysocks", "", "optional", 18),
    ]
    assert all(e.source_type == "setup-cfg" for e in evidence)


def test_setup_cfg_file_directive_is_dynamic() -> None:
    """'install_requires = file: x' is resolved at build time → info issue."""
    evidence, issues = parse_cfg((FIXTURES / "setup-directive.cfg").read_text())
    assert evidence == []
    assert [(i.code, i.severity) for i in issues] == [("DYNAMIC_DEPENDENCIES", "info")]


def test_broken_setup_cfg_is_a_malformed_file() -> None:
    """No section header → configparser error → MALFORMED_FILE."""
    evidence, issues = parse_cfg((FIXTURES / "broken" / "setup.cfg").read_text())
    assert evidence == []
    assert [i.code for i in issues] == ["MALFORMED_FILE"]


def test_setup_cfg_bad_entry_and_no_options() -> None:
    """An invalid requirement is an issue; a file without [options] gives nothing."""
    evidence, issues = parse_cfg("[options]\ninstall_requires =\n    ok\n    bad!!\n")
    assert [e.raw_name for e in evidence] == ["ok"]
    assert [i.code for i in issues] == ["MALFORMED_LINE"]
    assert parse_cfg("[metadata]\nname = x\n") == ([], [])
