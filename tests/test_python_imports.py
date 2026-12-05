"""Tests for the Python and notebook import scanner (analyzer/scanners/python_imports.py)."""

import json
from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.scanners.common import ScanResult
from analyzer.scanners.python_imports import (
    find_imports,
    find_imports_by_line,
    python_code,
    scan_notebook,
    scan_python_file,
)

SAMPLES = Path(__file__).parent / "fixtures" / "sources" / "python"
PROJECT = Project(id="python:.", path=".", ecosystem="python", has_manifest=True)


def scan(name: str, is_test: bool = False) -> ScanResult:
    """Scan one sample file (a .py file or a notebook)."""
    text = (SAMPLES / name).read_text()
    scanner = scan_notebook if name.endswith(".ipynb") else scan_python_file
    return scanner(name, text, PROJECT, is_test)


def hits(evidence: list[Evidence]) -> list[tuple]:
    """(line, package, full module, tags) of each clue."""
    return [(item.line, item.raw_name, item.location, item.tags) for item in evidence]


def codes(result: ScanResult) -> list[str]:
    """Issue codes in order."""
    return [issue.code for issue in result.issues]


# --- .py files ----------------------------------------------------------------------------------


def test_sample_finds_every_import_form() -> None:
    """Plain, dotted, 'as', from-imports; relative ones skipped; optional / type-only / dynamic
    tags from where the import sits; a string that looks like an import is not one."""
    result = scan("sample.py")
    assert hits(result.evidence) == [
        (2, "os", "os", []),
        (3, "os", "os.path", []),
        (3, "json", "json", []),
        (4, "google", "google.cloud.storage", []),
        (5, "collections", "collections", []),
        (6, "xml", "xml.etree", []),
        (10, "typing", "typing", []),
        (11, "typing", "typing", []),
        (14, "ujson", "ujson", ["optional"]),
        (16, "simplejson", "simplejson", ["optional"]),
        (18, "after_try", "after_try", []),
        (20, "in_finally", "in_finally", []),
        (23, "must_have", "must_have", []),
        (28, "anything", "anything", ["optional"]),
        (33, "numpy", "numpy", ["type-only"]),
        (35, "pandas", "pandas", []),
        (38, "scipy", "scipy", ["type-only"]),
        (42, "importlib", "importlib", []),
        (43, "importlib", "importlib", []),
        (45, "yaml", "yaml", ["dynamic"]),
        (46, "toml", "toml.decoder", ["dynamic"]),
        (47, "requests", "requests", ["dynamic"]),
    ]


def test_sample_counts_computed_dynamic_imports() -> None:
    """A computed name (variable, f-string, no argument) is counted and reported once."""
    result = scan("sample.py")
    assert result.unknown_dynamic == 3
    assert codes(result) == ["DYNAMIC_IMPORT_UNKNOWN"]
    assert "line 49, line 50, line 51" in result.issues[0].message
    assert result.issues[0].severity == "info"


def test_evidence_fields() -> None:
    """kind observed, no version, the line text, source type and project."""
    item = scan("sample.py").evidence[3]
    assert (item.kind, item.version_spec, item.line_text) == (
        "observed",
        "",
        "import google.cloud.storage",
    )
    assert (item.source_type, item.project_id, item.scope, item.cell) == (
        "python-import",
        "python:.",
        "",
        None,
    )


def test_test_files_are_tagged() -> None:
    """Imports in a test file get scope 'test' and the tag 'test'."""
    item = scan("sample.py", is_test=True).evidence[0]
    assert (item.scope, item.tags) == ("test", ["test"])


def test_python2_code_falls_back_to_line_by_line() -> None:
    """'print "x"' is not Python 3: imports are found by line, and the file is reported."""
    result = scan("py2.py")
    assert hits(result.evidence) == [
        (2, "urllib2", "urllib2", ["regex-fallback"]),
        (2, "cPickle", "cPickle", ["regex-fallback"]),
        (3, "twisted", "twisted.internet", ["regex-fallback"]),
        (5, "indented_inside_block", "indented_inside_block", ["regex-fallback"]),
    ]
    assert codes(result) == ["MALFORMED_SOURCE"]
    assert result.issues[0].severity == "warning"


@pytest.mark.parametrize("code", ["x = 1\x00\n", "(" * 300 + ")" * 300 + "\n"])
def test_unreadable_code_never_crashes(code: str) -> None:
    """A null byte or very deep nesting can't be parsed: None, so the fallback is used."""
    assert find_imports(code) is None


def test_odd_escapes_do_not_print_warnings(recwarn: pytest.WarningsRecorder) -> None:
    """Python warns about '\\d' in a normal string; the scanner keeps that quiet."""
    found = find_imports('import re\npattern = "\\d+"\n')
    assert found is not None
    assert [hit.module for hit in found[0]] == ["re"]
    assert len(recwarn) == 0


def test_fallback_skips_relative_and_non_imports() -> None:
    """Only real 'import' / 'from … import' lines at any indentation."""
    found = find_imports_by_line("from .x import y\nimportant = 1\nfrom a.b import c\n")
    assert [(hit.module, hit.line) for hit in found] == [("a.b", 3)]


def test_line_text_is_redacted() -> None:
    """A credential written on an import line never reaches the output."""
    text = "import a  # see https://user:secret@example.com/x\n"
    item = scan_python_file("a.py", text, PROJECT, False).evidence[0]
    assert "secret" not in item.line_text


# --- notebooks ----------------------------------------------------------------------------------


def test_notebook_code_cells_are_scanned() -> None:
    """Markdown skipped; magic and shell lines blanked (line numbers kept); '%%bash' cells
    skipped, '%%time' cells read; a cell Python can't read falls back to line by line."""
    result = scan("notebook.ipynb")
    found = [(item.cell, item.line, item.raw_name, item.tags) for item in result.evidence]
    assert found == [
        (2, 3, "pandas", []),
        (4, 2, "numpy", []),
        (5, 2, "requests", ["regex-fallback"]),
        (6, 1, "importlib", []),
    ]
    assert {item.source_type for item in result.evidence} == {"notebook-import"}
    assert result.evidence[0].line_text == "import pandas as pd"
    assert codes(result) == ["MALFORMED_SOURCE", "DYNAMIC_IMPORT_UNKNOWN"]
    assert "cell 5" in result.issues[0].message
    assert "cell 6 line 2" in result.issues[1].message
    assert result.unknown_dynamic == 1


def test_notebook_format_3_uses_worksheets() -> None:
    """Old notebooks keep cells under 'worksheets' and code under 'input'."""
    result = scan("notebook_v3.ipynb")
    assert [(item.cell, item.raw_name) for item in result.evidence] == [(1, "matplotlib")]


def test_notebook_in_another_language_is_not_scanned() -> None:
    """An R notebook would give nonsense: skipped with an info issue."""
    result = scan("notebook_r.ipynb")
    assert result.evidence == []
    assert codes(result) == ["NOTEBOOK_NOT_PYTHON"]
    assert "r notebook" in result.issues[0].message


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ('{"cells": [', "not valid JSON"),
        ("[1, 2]", "expected a JSON object"),
    ],
)
def test_broken_notebooks(text: str, detail: str) -> None:
    """Broken JSON, or JSON that is not an object → MALFORMED_FILE."""
    result = scan_notebook("x.ipynb", text, PROJECT, False)
    assert result.evidence == []
    assert codes(result) == ["MALFORMED_FILE"]
    assert detail in result.issues[0].message


def test_broken_sample_file_is_malformed() -> None:
    """The broken fixture notebook."""
    assert codes(scan("broken.ipynb")) == ["MALFORMED_FILE"]


def test_notebook_odd_shapes() -> None:
    """No cells, metadata that is not an object, worksheets that are not lists or objects."""
    for data in (
        {},
        {"metadata": "x", "cells": []},
        {"worksheets": "x"},
        {"worksheets": ["x", {"cells": "y"}]},
        {"metadata": {"kernelspec": {"language": 3}, "language_info": {"name": "Python"}}},
    ):
        result = scan_notebook("x.ipynb", json.dumps(data), PROJECT, False)
        assert (result.evidence, result.issues) == ([], [])


@pytest.mark.parametrize(
    ("cell", "code"),
    [
        ({"cell_type": "code", "source": "%%\nimport a"}, None),
        ({"cell_type": "code", "source": "%%capture out\nimport a"}, "\nimport a"),
        ({"cell_type": "code", "source": ""}, ""),
        ({"cell_type": "raw", "source": "import a"}, None),
        ({"cell_type": "code", "input": "import a"}, "import a"),
    ],
)
def test_python_code(cell: dict, code: str | None) -> None:
    """Which cells count as Python, and what is left after magic lines are blanked."""
    assert python_code(cell) == code


def test_except_star_and_calls_of_calls() -> None:
    """'except* ImportError' (exception groups) also marks imports optional; a call whose
    function is itself a call ('f()("x")') is not mistaken for a dynamic import."""
    found = find_imports("try:\n    import a\nexcept* ImportError:\n    pass\nf()('b')\n")
    assert found is not None
    assert [(hit.module, hit.tags) for hit in found[0]] == [("a", ["optional"])]
