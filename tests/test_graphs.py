"""Tests for the project graph and the evidence graph (spec 5.12)."""

import random

from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.graphs import build_graphs, dependency_node_id
from analyzer.models import Dependency, Evidence, Project
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"


def ev(kind: str, file: str, line: int = 1, project: str = "python:.") -> Evidence:
    """One clue of the given kind in a file."""
    return Evidence(
        kind=kind,
        raw_name="x",
        version_spec="",
        file_path=file,
        line=line,
        line_text="",
        project_id=project,
        scope="runtime",
        source_type="requirements",
    )


def dep(name: str, evidence: list[Evidence], project: str = "python:.") -> Dependency:
    """A dependency row with the given clues."""
    return Dependency(
        name=name,
        ecosystem="python",
        project_id=project,
        scopes=["runtime"],
        status="Declared and observed",
        observed=True,
        version_certainty="exact",
        version_source="lockfile",
        resolved_version="1.0",
        declared_specs=["==1.0"],
        evidence=evidence,
        confidence="High",
        confidence_breakdown="High 100",
        purpose="runtime library",
    )


PROJECTS = [
    Project(id="python:.", path=".", ecosystem="python"),
    Project(id="python:api", path="api", ecosystem="python"),
]
DEPENDENCIES = [
    dep(
        "flask",
        [
            ev("declared", "requirements.txt", 1),
            ev("resolved", "poetry.lock", 10),
            ev("observed", "app.py", 1),
            ev("observed", "app.py", 7),
            ev("observed", "views.py", 2),
        ],
    ),
    dep("flask", [ev("declared", "api/requirements.txt", project="python:api")], "python:api"),
    dep("redis", [ev("infrastructure", "docker-compose.yml", 4), ev("other", "notes.txt")]),
]


def test_node_ids() -> None:
    """A dependency node's id is its merge key: project, ecosystem, name."""
    assert dependency_node_id(DEPENDENCIES[0]) == "dep:python:.:python:flask"


def test_project_graph() -> None:
    """Repository → each project → each of its rows; one node per row."""
    graph = build_graphs("octo/demo", PROJECTS, DEPENDENCIES).project
    assert [(n.id, n.kind) for n in graph.nodes] == [
        ("repo", "repository"),
        ("project:python:.", "project"),
        ("project:python:api", "project"),
        ("dep:python:.:python:flask", "dependency"),
        ("dep:python:.:python:redis", "dependency"),
        ("dep:python:api:python:flask", "dependency"),
    ]
    assert [(e.source, e.target, e.label) for e in graph.edges] == [
        ("project:python:.", "dep:python:.:python:flask", "depends on"),
        ("project:python:.", "dep:python:.:python:redis", "depends on"),
        ("project:python:api", "dep:python:api:python:flask", "depends on"),
        ("repo", "project:python:.", "contains"),
        ("repo", "project:python:api", "contains"),
    ]
    root = graph.nodes[0]
    assert (root.label, root.title) == ("octo/demo", "Repository octo/demo")
    assert graph.nodes[1].title == "python:.: 2 direct dependencies"
    assert graph.nodes[2].title == "python:api: 1 direct dependency"


def test_dependency_node_carries_status_and_confidence() -> None:
    """Dependency nodes have what the drawing needs for colour and hover text."""
    node = build_graphs("octo/demo", PROJECTS, DEPENDENCIES).project.nodes[3]
    assert node.label == "flask"
    assert node.projects == ["python:."]
    assert (node.status, node.confidence) == ("Declared and observed", "High")
    assert node.title == ("flask (python, 1.0): Declared and observed; High 100; runtime library")


def test_dependency_title_without_resolved_version() -> None:
    """The title falls back to the declared specs, then to 'no version'."""
    row = dep("a", [])
    row.resolved_version = None
    assert "(python, ==1.0)" in build_graphs("r", [], [row]).project.nodes[1].title
    row.declared_specs = []
    assert "(python, no version)" in build_graphs("r", [], [row]).project.nodes[1].title


def test_evidence_graph() -> None:
    """File → dependency, one labelled edge per kind of clue; repeated lines are one edge."""
    graph = build_graphs("octo/demo", PROJECTS, DEPENDENCIES).evidence
    files = [(n.id, n.projects) for n in graph.nodes if n.kind == "file"]
    assert files == [
        ("file:api/requirements.txt", ["python:api"]),
        ("file:app.py", ["python:."]),
        ("file:docker-compose.yml", ["python:."]),
        ("file:poetry.lock", ["python:."]),
        ("file:requirements.txt", ["python:."]),
        ("file:views.py", ["python:."]),
    ]
    assert [(e.source, e.target, e.label, e.title) for e in graph.edges] == [
        (
            "file:api/requirements.txt",
            "dep:python:api:python:flask",
            "declares",
            "declares on 1 line(s)",
        ),
        ("file:app.py", "dep:python:.:python:flask", "imports", "imports on 2 line(s)"),
        (
            "file:docker-compose.yml",
            "dep:python:.:python:redis",
            "declares",
            "declares on 1 line(s)",
        ),
        ("file:poetry.lock", "dep:python:.:python:flask", "resolves", "resolves on 1 line(s)"),
        ("file:requirements.txt", "dep:python:.:python:flask", "declares", "declares on 1 line(s)"),
        ("file:views.py", "dep:python:.:python:flask", "imports", "imports on 1 line(s)"),
    ]
    assert "file:notes.txt" not in {n.id for n in graph.nodes}  # unknown clue kinds: no edge


def test_shared_file_lists_every_project() -> None:
    """A file with clues for two projects lists both."""
    rows = [
        dep("a", [ev("infrastructure", "compose.yml")]),
        dep("b", [ev("infrastructure", "compose.yml", project="python:api")], "python:api"),
    ]
    graph = build_graphs("r", PROJECTS, rows).evidence
    assert graph.nodes[0].projects == ["python:.", "python:api"]


def test_order_does_not_depend_on_input_order() -> None:
    """Shuffled projects and rows give the same graphs."""
    expected = build_graphs("octo/demo", PROJECTS, DEPENDENCIES)
    for seed in range(5):
        rng = random.Random(seed)
        projects, rows = PROJECTS[:], DEPENDENCIES[:]
        rng.shuffle(projects)
        rng.shuffle(rows)
        assert build_graphs("octo/demo", projects, rows) == expected


def test_graphs_end_to_end() -> None:
    """analyze() builds both graphs; every edge joins two nodes that exist."""
    result = analyze(URL, client=FakeGitHubClient(FIXTURE_REPOS / "mixed_monorepo"))
    for graph in (result.graphs.project, result.graphs.evidence):
        ids = {node.id for node in graph.nodes}
        assert len(ids) == len(graph.nodes)
        assert all(edge.source in ids and edge.target in ids for edge in graph.edges)
    dependency_nodes = [n for n in result.graphs.project.nodes if n.kind == "dependency"]
    assert len(dependency_nodes) == len(result.dependencies)
    assert result.graphs.project.nodes[0].label == "octo/demo"
