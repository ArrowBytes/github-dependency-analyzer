"""The two graphs of spec 5.12, as plain nodes and edges (drawn later: vis-network in the
browser and the report, networkx + matplotlib for PNG / SVG images).

- Project graph: repository → project → direct dependency. There is one dependency node per
  dependency row (per project), so its colour can show that row's status (owner decision);
  the same package in two projects is two nodes.
- Evidence graph: file → dependency, one edge per kind of clue, labelled "declares"
  (manifest, Dockerfile, Compose), "resolves" (lockfile), "imports" (source code) or
  "references" (package.json script). Several lines of one file give one edge; its title
  says how many lines.

Only the dependency rows shown are drawn (names seen only in lockfiles are not rows).
Node and edge lists are sorted, so the same input always gives the same graphs.
"""

from analyzer.models import Dependency, Evidence, Graph, GraphEdge, GraphNode, Graphs, Project

REPOSITORY_ID = "repo"
EDGE_LABELS = {
    "declared": "declares",
    "infrastructure": "declares",
    "resolved": "resolves",
    "observed": "imports",
    "referenced": "references",
}


def build_graphs(repo_name: str, projects: list[Project], dependencies: list[Dependency]) -> Graphs:
    """Both graphs for one run; repo_name is 'owner/repo'."""
    return Graphs(
        project=project_graph(repo_name, projects, dependencies),
        evidence=evidence_graph(dependencies),
    )


def project_node_id(project_id: str) -> str:
    """'project:python:.'"""
    return f"project:{project_id}"


def dependency_node_id(dependency: Dependency) -> str:
    """'dep:python:.:python:flask' (project, ecosystem, name: the merge key)."""
    return f"dep:{dependency.project_id}:{dependency.ecosystem}:{dependency.name}"


def dependency_node(dependency: Dependency) -> GraphNode:
    """A dependency node, with its status and confidence for colouring and hover text."""
    version = dependency.resolved_version or ", ".join(dependency.declared_specs) or "no version"
    return GraphNode(
        id=dependency_node_id(dependency),
        label=dependency.name,
        kind="dependency",
        projects=[dependency.project_id],
        status=dependency.status,
        confidence=dependency.confidence,
        title=(
            f"{dependency.name} ({dependency.ecosystem}, {version}): {dependency.status}; "
            f"{dependency.confidence_breakdown}; {dependency.purpose}"
        ),
    )


def project_graph(repo_name: str, projects: list[Project], dependencies: list[Dependency]) -> Graph:
    """Repository → projects → their dependencies."""
    counts: dict[str, int] = {}
    for dependency in dependencies:
        counts[dependency.project_id] = counts.get(dependency.project_id, 0) + 1
    nodes = [GraphNode(REPOSITORY_ID, repo_name, "repository", title=f"Repository {repo_name}")]
    edges: list[GraphEdge] = []
    for project in projects:
        node_id = project_node_id(project.id)
        count = counts.get(project.id, 0)
        nodes.append(
            GraphNode(
                node_id,
                project.id,
                "project",
                projects=[project.id],
                title=f"{project.id}: {count} direct dependenc{'y' if count == 1 else 'ies'}",
            )
        )
        edges.append(GraphEdge(REPOSITORY_ID, node_id, "contains", project.id))
    for dependency in dependencies:
        nodes.append(dependency_node(dependency))
        edges.append(
            GraphEdge(
                project_node_id(dependency.project_id),
                dependency_node_id(dependency),
                "depends on",
                dependency.project_id,
            )
        )
    return sorted_graph(nodes, edges)


def evidence_graph(dependencies: list[Dependency]) -> Graph:
    """Files → dependencies, one labelled edge per (file, dependency, kind of clue)."""
    files: dict[str, set[str]] = {}
    lines: dict[tuple[str, str, str], set[int]] = {}
    project_of: dict[tuple[str, str, str], str] = {}
    nodes: list[GraphNode] = []
    for dependency in dependencies:
        nodes.append(dependency_node(dependency))
        target = dependency_node_id(dependency)
        for item in dependency.evidence:
            label = edge_label(item)
            if label is None:
                continue
            source = f"file:{item.file_path}"
            files.setdefault(item.file_path, set()).add(dependency.project_id)
            key = (source, target, label)
            lines.setdefault(key, set()).add(item.line)
            project_of[key] = dependency.project_id
    for path, project_ids in files.items():
        nodes.append(GraphNode(f"file:{path}", path, "file", sorted(project_ids), title=path))
    edges = [
        GraphEdge(
            source,
            target,
            label,
            project_of[(source, target, label)],
            title=f"{label} on {len(found)} line(s)",
        )
        for (source, target, label), found in lines.items()
    ]
    return sorted_graph(nodes, edges)


def edge_label(item: Evidence) -> str | None:
    """The edge label for one clue: 'declares', 'resolves', 'imports', 'references'."""
    return EDGE_LABELS.get(item.kind)


def sorted_graph(nodes: list[GraphNode], edges: list[GraphEdge]) -> Graph:
    """Nodes sorted by kind order then id; edges by source, target, label."""
    order = {"repository": 0, "project": 1, "file": 2, "dependency": 3}
    return Graph(
        nodes=sorted(nodes, key=lambda node: (order.get(node.kind, 9), node.id)),
        edges=sorted(edges, key=lambda edge: (edge.source, edge.target, edge.label)),
    )
