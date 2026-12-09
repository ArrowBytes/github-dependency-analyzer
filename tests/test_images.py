"""Tests for the PNG / SVG pictures of the project graph (spec 5.12)."""

from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.models import AnalysisResult, GraphNode
from analyzer.output import images
from analyzer.output.images import overview, ring_layout, slug, unique_name, write_images
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"


def result_for(repo: str) -> AnalysisResult:
    """Analyze a fixture repo offline."""
    return analyze(URL, client=FakeGitHubClient(FIXTURE_REPOS / repo))


@pytest.fixture(scope="module")
def node_full() -> AnalysisResult:
    """node_full: 7 projects, 14 dependency rows."""
    return result_for("node_full")


def test_overview_and_one_picture_per_project(node_full: AnalysisResult, tmp_path: Path) -> None:
    """An overview plus one PNG and one SVG per project that has dependencies."""
    files = write_images(node_full, tmp_path)
    assert files[:2] == ["graphs/overview.png", "graphs/overview.svg"]
    assert "graphs/project_node_packages_web.svg" in files
    projects_with_rows = {d.project_id for d in node_full.dependencies}
    assert len(files) == 2 * (1 + len(projects_with_rows))
    for relative in files:
        content = (tmp_path / relative).read_bytes()
        if relative.endswith(".png"):
            assert content.startswith(b"\x89PNG")
        else:
            assert content.startswith(b"<?xml")
            assert b"<dc:date>" not in content  # no creation date


def test_same_input_gives_identical_files(node_full: AnalysisResult, tmp_path: Path) -> None:
    """Two runs write byte-identical PNG and SVG files."""
    first = write_images(node_full, tmp_path / "a")
    second = write_images(node_full, tmp_path / "b")
    assert first == second
    for relative in first:
        assert (tmp_path / "a" / relative).read_bytes() == (tmp_path / "b" / relative).read_bytes()


def test_projects_without_dependencies_get_no_picture(tmp_path: Path) -> None:
    """A project with no rows is left out (an empty picture tells nothing)."""
    result = result_for("python_basic")
    result.dependencies = []
    result.graphs = images_graphs(result)
    assert write_images(result, tmp_path) == ["graphs/overview.png", "graphs/overview.svg"]


def images_graphs(result: AnalysisResult):
    """Rebuild the graphs after changing the rows."""
    from analyzer.graphs import build_graphs

    return build_graphs("octo/demo", result.projects, result.dependencies)


def test_big_overview_shows_projects_only(
    node_full: AnalysisResult, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Above the limit the overview is repository → projects, labelled with their counts."""
    monkeypatch.setattr(images, "OVERVIEW_MAX_DEPENDENCIES", 3)
    nodes, edges, positions, note = overview(node_full.graphs.project)
    assert {node.kind for node in nodes} == {"repository", "project"}
    assert {edge.label for edge in edges} == {"contains"}
    assert "node:packages/web (3)" in [node.label for node in nodes]
    assert set(positions) == {node.id for node in nodes}
    assert note == ""  # every project has dependencies and fits


def test_big_overview_keeps_the_largest_projects(
    node_full: AnalysisResult, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the project limit, the largest projects are kept (most dependencies first) and
    the title note says how many are left out."""
    monkeypatch.setattr(images, "OVERVIEW_MAX_DEPENDENCIES", 3)
    monkeypatch.setattr(images, "OVERVIEW_MAX_PROJECTS", 2)
    nodes, edges, _, note = overview(node_full.graphs.project)
    assert [node.label for node in nodes] == [
        "octo/demo",
        "node:tools/cli (4)",
        "node:packages/api (3)",
    ]
    assert len(edges) == 2
    assert note == "\n(the 2 largest of 7 projects; 5 not shown)"


def test_small_overview_shows_everything(node_full: AnalysisResult) -> None:
    """At or under the limit the overview has every node."""
    nodes, edges, _, note = overview(node_full.graphs.project)
    assert note == ""
    assert len(nodes) == len(node_full.graphs.project.nodes)
    assert len(edges) == len(node_full.graphs.project.edges)


def test_ring_layout_fills_growing_rings() -> None:
    """The center sits in the middle; rings hold 16, 32, ... nodes."""
    center = GraphNode("p", "p", "project")
    others = [GraphNode(f"d{i}", f"d{i}", "dependency") for i in range(20)]
    positions = ring_layout(center, [center, *others])
    assert positions["p"] == (0.0, 0.0)
    radius = {round((x * x + y * y) ** 0.5, 3) for node, (x, y) in positions.items() if node != "p"}
    assert len(radius) == 2  # 16 on the first ring, 4 on the second


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("node:packages/web-app", "node_packages_web_app"),
        ("python:.", "python"),
        ("infrastructure:.", "infrastructure"),
        ("::", "root"),
    ],
)
def test_slug(text: str, expected: str) -> None:
    """Project ids become safe file-name parts."""
    assert slug(text) == expected


def test_unique_name_adds_a_number() -> None:
    """Two projects with the same slug get different file names."""
    used: set[str] = set()
    assert [unique_name("project_a_b", used) for _ in range(3)] == [
        "project_a_b",
        "project_a_b_2",
        "project_a_b_3",
    ]


def test_each_status_has_its_own_marker() -> None:
    """Dependency nodes are drawn with their status shape (as in the report), so the images
    don't rely on colour alone; repository and project nodes stay circles."""
    from analyzer.output.palette import STATUS_COLORS, STATUS_SHAPES

    markers = {
        status: images.node_marker(
            GraphNode(id=status, label=status, kind="dependency", status=status)
        )
        for status in STATUS_SHAPES
    }
    assert len(set(markers.values())) == len(markers)
    assert images.node_marker(GraphNode(id="p", label="p", kind="project")) == "o"
    legend = images.legend_marker("Conflicting declaration")
    assert legend.get_marker() == "*"
    assert legend.get_color() == STATUS_COLORS["Conflicting declaration"]
