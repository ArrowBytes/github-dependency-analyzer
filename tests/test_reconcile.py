"""Tests for name normalization and the basic M1 reconciler."""

import pytest

from analyzer.models import Evidence
from analyzer.normalize import normalize_python_name
from analyzer.reconcile import (
    STATUS_UNABLE,
    exact_pin,
    reconcile,
    transitive_counts,
    version_certainty,
)


def declared(
    name: str,
    spec: str = "",
    line: int = 1,
    project_id: str = "python:.",
    tags: list[str] | None = None,
    scope: str = "runtime",
    ref: str = "",
) -> Evidence:
    """A 'declared' Evidence item for tests."""
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path="requirements.txt",
        line=line,
        line_text=f"{name}{spec}",
        project_id=project_id,
        scope=scope,
        tags=tags or [],
        ref=ref,
    )


def locked(name: str, spec: str, project_id: str = "python:.", tags: list[str] | None = None):
    """A lockfile ('resolved') Evidence item for tests."""
    return Evidence(
        kind="resolved",
        raw_name=name,
        version_spec=spec,
        file_path="Pipfile.lock",
        line=1,
        line_text="",
        project_id=project_id,
        scope="runtime",
        tags=["lock-entry", *(tags or [])],
    )


def constraint(name: str, spec: str) -> Evidence:
    """An entry from a '-c' constraints file."""
    return declared(name, spec, tags=["constraint"])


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


SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([declared("x", "==3.1.3")], ("exact", "pinned in manifest", "3.1.3")),
        ([declared("x", "<3,>=2.31")], ("constrained", "range in manifest", None)),
        ([declared("x", "==1.*")], ("constrained", "range in manifest", None)),
        ([declared("x")], ("unbounded", "none", None)),
        ([declared("x", ">=1"), locked("x", "==1.4.2")], ("exact", "lockfile", "1.4.2")),
        ([declared("x", "==1.0"), locked("x", "==1.4.2")], ("exact", "lockfile", "1.4.2")),
        ([declared("x", tags=["git", "git-commit"], ref=SHA)], ("exact", "git commit", SHA)),
        (
            [declared("x", tags=["git", "git-branch"], ref="main")],
            ("unbounded", "git branch", None),
        ),
        ([declared("x"), constraint("x", "==2.0")], ("exact", "constraints file", "2.0")),
        (
            [declared("x"), constraint("x", ">=2")],
            ("constrained", "range in constraints file", None),
        ),
        ([declared("x", tags=["env-var"])], ("unknown", "unable to determine", None)),
        ([declared("x", tags=["local"])], ("unknown", "unable to determine", None)),
        ([declared("x", tags=["url"]), declared("x")], ("unbounded", "none", None)),
        ([locked("x", "")], ("unbounded", "none", None)),
    ],
)
def test_version_certainty(items: list[Evidence], expected: tuple) -> None:
    """First matching rule wins: lockfile > git commit > manifest pin > constraint pin > range
    > git branch > unknown-only (env var / local / URL) > unbounded."""
    assert version_certainty(items) == expected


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


def test_lock_and_constraint_only_names_are_not_dependencies() -> None:
    """Only directly declared names become dependencies; the rest are counted per project."""
    evidence = [
        declared("flask", ">=3"),
        locked("flask", "==3.1.3"),
        locked("werkzeug", "==3.1.3"),
        constraint("urllib3", "==2.2.3"),
        locked("click", "==8.1.7", project_id="python:api"),
    ]
    dependencies = reconcile(evidence)
    assert [d.name for d in dependencies] == ["flask"]
    assert transitive_counts(evidence) == {"python:.": 2, "python:api": 1}


def test_lock_evidence_is_kept_but_adds_no_scope_or_spec() -> None:
    """The dependency keeps every clue; scopes and declared specs come from declarations."""
    flask = reconcile([declared("flask", ">=3", scope="dev"), locked("flask", "==3.1.3")])[0]
    assert flask.scopes == ["dev"]
    assert flask.declared_specs == [">=3"]
    assert [e.kind for e in flask.evidence] == ["declared", "resolved"]
    assert flask.resolved_version == "3.1.3"
