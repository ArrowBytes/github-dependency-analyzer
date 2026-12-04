"""Tests for name normalization and the basic M1 reconciler."""

import pytest

from analyzer.models import Evidence
from analyzer.normalize import normalize_python_name
from analyzer.reconcile import STATUS_UNABLE, exact_pin, reconcile, version_certainty


def declared(name: str, spec: str = "", line: int = 1, project_id: str = "python:.") -> Evidence:
    """A 'declared' Evidence item for tests."""
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path="requirements.txt",
        line=line,
        line_text=f"{name}{spec}",
        project_id=project_id,
        scope="runtime",
    )


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Flask", "flask"),
        ("python_dotenv", "python-dotenv"),
        ("zope.interface", "zope-interface"),
        ("Foo__Bar--Baz..Qux", "foo-bar-baz-qux"),
        ("requests", "requests"),
    ],
)
def test_normalize_python_name(raw: str, normalized: str) -> None:
    """Names are lowercased and runs of '-', '_', '.' become one '-' (PEP 503)."""
    assert normalize_python_name(raw) == normalized


@pytest.mark.parametrize(
    ("spec", "version"),
    [
        ("==1.2.3", "1.2.3"),
        ("===1.0", "1.0"),
        ("==1.*", None),
        (">=1.0", None),
        ("<2,>=1", None),
        ("", None),
        ("not a spec", None),
    ],
)
def test_exact_pin(spec: str, version: str | None) -> None:
    """Only a single exact pin counts as an exact version."""
    assert exact_pin(spec) == version


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        (["==3.1.3"], ("exact", "pinned in manifest", "3.1.3")),
        (["<3,>=2.31"], ("constrained", "range in manifest", None)),
        (["==1.*"], ("constrained", "range in manifest", None)),
        ([], ("unbounded", "none", None)),
    ],
)
def test_version_certainty(specs: list[str], expected: tuple) -> None:
    """Exact pin → exact; any other range → constrained; no version → unbounded."""
    assert version_certainty(specs) == expected


def test_spellings_are_merged_and_all_evidence_is_kept() -> None:
    """'Python_Dotenv' and 'python-dotenv' become one dependency with both evidence items."""
    dependencies = reconcile([declared("Python_Dotenv", line=1), declared("python-dotenv", line=5)])
    assert len(dependencies) == 1
    assert dependencies[0].name == "python-dotenv"
    assert [e.line for e in dependencies[0].evidence] == [1, 5]


def test_same_name_in_different_projects_stays_separate() -> None:
    """The merge key includes the project, so two projects keep their own entries."""
    dependencies = reconcile([declared("flask", project_id="a"), declared("flask", project_id="b")])
    assert [d.project_id for d in dependencies] == ["a", "b"]


def test_output_is_sorted_and_status_is_unable_to_determine() -> None:
    """Dependencies are sorted by name; without import scanning the status is honest."""
    dependencies = reconcile([declared("requests"), declared("Flask", "==3.1.3")])
    assert [d.name for d in dependencies] == ["flask", "requests"]
    assert all(d.status == STATUS_UNABLE and d.observed is False for d in dependencies)
    assert dependencies[0].version_certainty == "exact"
    assert dependencies[0].resolved_version == "3.1.3"
    assert dependencies[0].notes
