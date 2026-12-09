"""PNG and SVG pictures of the project graph (spec 5.12), drawn with networkx + matplotlib.

- overview: repository → projects → dependencies. Above OVERVIEW_MAX_DEPENDENCIES dependency
  nodes the picture would be unreadable, so it then shows repository → projects only, each
  project labelled with its number of dependencies (owner decision): only projects that have
  dependencies, the OVERVIEW_MAX_PROJECTS largest, on rings; the title says how many are
  left out.
- one picture per project with dependencies: the project in the middle, its dependencies in
  rings around it, coloured by status.

The evidence graph (file → dependency) is interactive only (in report.html): with thousands
of lines a picture of it can't be read (owner decision).

No window is ever opened: figures are made with matplotlib's Figure class directly (no
pyplot), which draws off-screen and is safe inside the web server. The same input gives the
same files: layouts are fixed (rings, or a seeded spring layout), the SVG creation date is
left out and the SVG id salt is fixed.
"""

import math
import re
from pathlib import Path

import matplotlib
import networkx as nx
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from analyzer.models import AnalysisResult, Graph, GraphEdge, GraphNode
from analyzer.output.palette import (
    EDGE_COLOR,
    STATUS_COLORS,
    STATUS_SHAPES,
    UNKNOWN_COLOR,
    node_color,
)

GRAPHS_DIR = "graphs"
FORMATS = ("png", "svg")
OVERVIEW_MAX_DEPENDENCIES = 150
OVERVIEW_MAX_PROJECTS = 60  # in the projects-only overview
LAYOUT_SEED = 7
FIRST_RING = 16  # dependencies on the first ring around a project; ring k holds k times more
NODE_SIZES = {"repository": 900, "project": 600, "dependency": 220}
SAVE_SETTINGS = {"svg.hashsalt": "dependency-analyzer"}  # same ids in every SVG
SVG_METADATA = {"Date": None}  # no creation date, so two runs give identical files


def write_images(result: AnalysisResult, folder: Path) -> list[str]:
    """Draw the overview and one picture per project into folder/graphs/.

    Returns the written files relative to folder, e.g. ['graphs/overview.png', ...].
    """
    graph = result.graphs.project
    caption = f"{result.snapshot.owner}/{result.snapshot.repo} @ {result.snapshot.short_sha}"
    nodes, edges, positions, left_out = overview(graph)
    title = f"{caption}: projects and direct dependencies{left_out}"
    pictures = [("overview", title, nodes, edges, positions)]
    used: set[str] = {"overview"}
    for project_node in (node for node in graph.nodes if node.kind == "project"):
        nodes, edges = project_part(graph, project_node)
        if len(nodes) == 1:
            continue  # no dependencies: nothing to draw
        name = unique_name(f"project_{slug(project_node.label)}", used)
        title = f"{caption}: {project_node.label}"
        pictures.append((name, title, nodes, edges, ring_layout(project_node, nodes)))
    (folder / GRAPHS_DIR).mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for name, title, nodes, edges, positions in pictures:
        figure = draw(nodes, edges, positions, title)
        for extension in FORMATS:
            relative = f"{GRAPHS_DIR}/{name}.{extension}"
            save(figure, folder / relative, extension)
            written.append(relative)
    return written


def slug(text: str) -> str:
    """A safe file-name part: 'node:packages/web-app' → 'node_packages_web_app'."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "root"


def unique_name(name: str, used: set[str]) -> str:
    """name, or name_2, name_3, ... if already used (e.g. 'a-b' and 'a_b' give one slug)."""
    candidate, number = name, 1
    while candidate in used:
        number += 1
        candidate = f"{name}_{number}"
    used.add(candidate)
    return candidate


Positions = dict[str, tuple[float, float]]


def overview(graph: Graph) -> tuple[list[GraphNode], list[GraphEdge], Positions, str]:
    """The overview's nodes, edges, layout and a title note on what is left out.

    For a big repo: repository → its largest projects (by number of dependencies), on rings.
    """
    dependencies = [node for node in graph.nodes if node.kind == "dependency"]
    if len(dependencies) <= OVERVIEW_MAX_DEPENDENCIES:
        return graph.nodes, graph.edges, spring_layout(graph.nodes, graph.edges), ""
    counts: dict[str, int] = {}
    for edge in graph.edges:
        if edge.label == "depends on":
            counts[edge.source] = counts.get(edge.source, 0) + 1
    projects = [node for node in graph.nodes if node.kind == "project" and counts.get(node.id)]
    projects.sort(key=lambda node: (-counts[node.id], node.id))  # largest first, inner rings
    shown = projects[:OVERVIEW_MAX_PROJECTS]
    root = next(node for node in graph.nodes if node.kind == "repository")
    nodes = [root, *(relabel(node, f"{node.label} ({counts[node.id]})") for node in shown)]
    ids = {node.id for node in nodes}
    edges = [edge for edge in graph.edges if edge.label == "contains" and edge.target in ids]
    total = sum(node.kind == "project" for node in graph.nodes)
    left_out = total - len(shown)
    note = (
        f"\n(the {len(shown)} largest of {total} projects; {left_out} not shown)"
        if left_out
        else ""
    )
    return nodes, edges, ring_layout(root, nodes), note


def relabel(node: GraphNode, label: str) -> GraphNode:
    """A copy of node with another label."""
    return GraphNode(node.id, label, node.kind, node.projects, node.status, node.confidence)


def project_part(graph: Graph, project: GraphNode) -> tuple[list[GraphNode], list[GraphEdge]]:
    """One project node and its dependency nodes, with the edges between them."""
    edges = [edge for edge in graph.edges if edge.source == project.id]
    targets = {edge.target for edge in edges}
    return [project, *(node for node in graph.nodes if node.id in targets)], edges


def ring_layout(center: GraphNode, nodes: list[GraphNode]) -> Positions:
    """The center node in the middle, the others on rings of FIRST_RING, 2×, 3×, ... nodes."""
    others = [node.id for node in nodes if node.id != center.id]
    rings: list[list[str]] = [[center.id]]
    start, size = 0, FIRST_RING
    while start < len(others):
        rings.append(others[start : start + size])
        start += size
        size += FIRST_RING
    return shell_layout(rings)


def shell_layout(rings: list[list[str]]) -> Positions:
    """Nodes on circles around the middle, in the given order (no randomness)."""
    graph = nx.Graph()
    for ring in rings:
        graph.add_nodes_from(ring)
    positions = nx.shell_layout(graph, nlist=rings)
    return {node: (float(x), float(y)) for node, (x, y) in positions.items()}


def spring_layout(nodes: list[GraphNode], edges: list[GraphEdge]) -> Positions:
    """A force layout (linked nodes pulled together) with a fixed seed, so it never changes."""
    graph = nx.Graph()
    graph.add_nodes_from(node.id for node in nodes)
    graph.add_edges_from((edge.source, edge.target) for edge in edges)
    spacing = 2 / math.sqrt(max(len(nodes), 1))
    positions = nx.spring_layout(graph, k=spacing, seed=LAYOUT_SEED, iterations=100)
    return {node: (float(x), float(y)) for node, (x, y) in positions.items()}


def draw(
    nodes: list[GraphNode], edges: list[GraphEdge], positions: Positions, title: str
) -> Figure:
    """One figure: arrows, coloured nodes, labels, a status legend and a title."""
    side = min(28.0, max(8.0, 4 + 1.1 * math.sqrt(len(nodes))))
    figure = Figure(figsize=(side, side * 0.8))
    axes = figure.add_subplot()
    axes.set_axis_off()
    axes.set_title(title, fontsize=12)
    graph = nx.DiGraph()
    graph.add_nodes_from(node.id for node in nodes)
    graph.add_edges_from((edge.source, edge.target) for edge in edges)
    nx.draw_networkx_edges(
        graph, positions, ax=axes, edge_color=EDGE_COLOR, arrows=True, arrowsize=8, width=0.8
    )
    # matplotlib draws one marker shape per call, so the nodes are drawn in groups by shape.
    for marker in dict.fromkeys(node_marker(node) for node in nodes):
        group = [node for node in nodes if node_marker(node) == marker]
        nx.draw_networkx_nodes(
            graph,
            positions,
            ax=axes,
            nodelist=[node.id for node in group],
            node_color=[node_color(node.kind, node.status) for node in group],
            node_size=[NODE_SIZES.get(node.kind, 220) for node in group],
            node_shape=marker,
        )
    lift = 0.03 * (
        max(y for _, y in positions.values()) - min(y for _, y in positions.values()) or 1
    )
    nx.draw_networkx_labels(
        graph,
        {node: (x, y + lift) for node, (x, y) in positions.items()},
        ax=axes,
        labels={node.id: node.label for node in nodes},
        font_size=7 if len(nodes) > 40 else 9,
        verticalalignment="bottom",
    )
    present = {node.status for node in nodes if node.kind == "dependency"}
    statuses = [status for status in STATUS_COLORS if status in present] + sorted(
        present - set(STATUS_COLORS)
    )  # legend order, as on the page and in the report
    if statuses:
        axes.legend(
            handles=[legend_marker(status) for status in statuses],
            loc="lower left",
            fontsize=8,
            frameon=False,
        )
    figure.tight_layout()
    return figure


# matplotlib markers for the status shapes (palette.STATUS_SHAPES): same shapes as the report.
MARKERS = {"dot": "o", "diamond": "D", "triangle": "^", "star": "*", "square": "s", "hexagon": "h"}


def node_marker(node: GraphNode) -> str:
    """A dependency's status shape; repository and project nodes stay circles."""
    if node.kind == "dependency":
        return MARKERS[STATUS_SHAPES.get(node.status, "dot")]
    return "o"


def legend_marker(status: str) -> Line2D:
    """The legend entry of a status: its shape in its colour."""
    return Line2D(
        [],
        [],
        marker=MARKERS[STATUS_SHAPES.get(status, "dot")],
        linestyle="",
        markersize=9,
        color=STATUS_COLORS.get(status, UNKNOWN_COLOR),
        label=status,
    )


def save(figure: Figure, path: Path, extension: str) -> None:
    """Save one format; SVGs without a date and with fixed ids."""
    with matplotlib.rc_context(SAVE_SETTINGS):
        if extension == "svg":
            figure.savefig(path, format="svg", metadata=SVG_METADATA)
        else:
            figure.savefig(path, format="png", dpi=100)
