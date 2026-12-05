"""Tests for categories and purpose (spec 5.10) and their data files."""

import pytest
import yaml

from analyzer.categories import (
    FRAMEWORKS_FILE,
    TOOLS_FILE,
    category_of,
    frameworks,
    is_tool,
    main_scope,
    purpose_of,
    stub_base,
)
from analyzer.models import Evidence
from analyzer.normalize import normalize_name


def image(source_type: str, tags: list[str] | None = None) -> Evidence:
    """An image clue from a Dockerfile or a Compose file."""
    return Evidence(
        kind="infrastructure",
        raw_name="postgres",
        version_spec="",
        file_path="Dockerfile",
        line=1,
        line_text="",
        project_id="infrastructure:.",
        scope="runtime",
        source_type=source_type,
        tags=tags or [],
    )


@pytest.mark.parametrize(
    ("name", "ecosystem", "items", "uncertain", "category"),
    [
        ("django", "python", [], False, "framework"),
        ("react", "node", [], False, "framework"),
        ("@angular/core", "node", [], False, "framework"),
        ("@types/react", "node", [], False, "type definitions"),
        ("types-requests", "python", [], False, "type definitions"),
        ("pandas-stubs", "python", [], False, "type definitions"),
        ("postgres", "docker", [image("dockerfile", ["service"])], False, "container image"),
        ("postgres", "docker", [image("compose", ["service"])], False, "service"),
        ("myorg/app", "docker", [image("compose")], False, "container image"),
        ("pytest", "python", [], False, "tool"),
        ("pytest-cov", "python", [], False, "tool"),  # plugin pattern
        ("eslint", "node", [], False, "tool"),
        ("eslint-plugin-react", "node", [], False, "tool"),
        ("@typescript-eslint/parser", "node", [], False, "tool"),
        ("@vitejs/plugin-react", "node", [], False, "tool"),
        ("somepkg", "python", [], True, "unknown"),
        ("pytest", "python", [], True, "tool"),  # a list match wins over 'unknown'
        ("requests", "python", [], False, "library"),
        ("lodash", "node", [], False, "library"),
    ],
)
def test_category_order(
    name: str, ecosystem: str, items: list[Evidence], uncertain: bool, category: str
) -> None:
    """The first rule of the table that fits wins."""
    assert category_of(name, ecosystem, items, uncertain) == category


def test_lists_are_per_ecosystem() -> None:
    """'next' is a Node framework, not a Python one; 'black' a Python tool only."""
    assert "next" in frameworks("node") and "next" not in frameworks("python")
    assert is_tool("black", "python") and not is_tool("black", "node")


@pytest.mark.parametrize(
    ("scopes", "category", "purpose"),
    [
        (["runtime"], "framework", "runtime framework"),
        (["dev"], "tool", "dev tool"),
        (["dev", "runtime"], "library", "runtime library"),
        (["test", "dev"], "tool", "dev tool"),
        (["runtime (inferred)"], "unknown", "runtime (inferred) unknown"),
        (["build"], "container image", "build container image"),
        (["peer", "dev"], "library", "peer library"),
        ([""], "library", "runtime library"),  # uv.lock gives no scope
        (["custom"], "library", "custom library"),
    ],
)
def test_purpose(scopes: list[str], category: str, purpose: str) -> None:
    """purpose = the main scope + the category."""
    assert purpose_of(scopes, category) == purpose


def test_main_scope_of_nothing() -> None:
    """No scope at all reads as runtime."""
    assert main_scope([]) == "runtime"


@pytest.mark.parametrize(
    ("name", "ecosystem", "base"),
    [
        ("@types/react", "node", "react"),
        ("@types/babel__core", "node", "@babel/core"),
        ("types-requests", "python", "requests"),
        ("requests-stubs", "python", "requests"),
        ("types-requests", "node", None),
        ("react", "node", None),
    ],
)
def test_stub_base(name: str, ecosystem: str, base: str | None) -> None:
    """The package a type-definition package describes."""
    assert stub_base(name, ecosystem) == base


def test_data_files_are_tidy() -> None:
    """Both files load, have python and node sections, and list no name twice."""
    framework_data = yaml.safe_load(FRAMEWORKS_FILE.read_text(encoding="utf-8"))
    tool_data = yaml.safe_load(TOOLS_FILE.read_text(encoding="utf-8"))
    for ecosystem in ("python", "node"):
        names = [normalize_name(n, ecosystem) for n in framework_data[ecosystem]]
        assert len(names) == len(set(names)), ecosystem
        tool_names = [normalize_name(n, ecosystem) for n in tool_data[ecosystem]["names"]]
        assert len(tool_names) == len(set(tool_names)), ecosystem
        assert not set(names) & set(tool_names), ecosystem
        assert tool_data[ecosystem]["patterns"]
