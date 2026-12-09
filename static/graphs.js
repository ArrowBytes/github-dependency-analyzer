// Draws the two interactive graphs (project graph and evidence graph) with vis-network.
// Shared by the analyzer page (loaded as a file) and report.html (inlined into it), so both
// draw the graphs the same way. Text from the repository is only ever set as plain text
// (node labels, Option text, textContent tooltips), never as HTML.
//
// The page must have: a <select id="graph-project">, <span id="graph-note">, and the two
// containers <div id="project-graph"> and <div id="evidence-graph">.

const GRAPH_NODE_SIZES = { repository: 26, project: 18, file: 10, dependency: 10 };
const graphNetworks = {};

// The colour of a node: dependencies by status, the rest by kind.
function graphNodeColor(node, colors) {
  if (node.kind === "dependency") return colors.status[node.status] || colors.unknown;
  return colors.kind[node.kind] || colors.unknown;
}

// A hover box holding plain text.
function graphTooltip(text) {
  const element = document.createElement("div");
  element.className = "graph-tooltip";
  element.textContent = text;
  return element;
}

// The part of a graph that belongs to one project ("" = everything).
function graphPart(graph, project) {
  if (project === "") return graph;
  const nodes = graph.nodes.filter((n) => n.kind === "repository" || n.projects.includes(project));
  const ids = new Set(nodes.map((n) => n.id));
  const edges = graph.edges.filter(
    (e) => e.project_id === project && ids.has(e.source) && ids.has(e.target),
  );
  return { nodes: nodes, edges: edges };
}

// The shape of a node: files are boxes; a dependency gets its status shape when the colours
// include one (the dark analyzer page does, so colour is never the only clue); else a dot.
function graphNodeShape(node, colors) {
  if (node.kind === "file") return "box";
  if (node.kind === "dependency" && colors.shapes) return colors.shapes[node.status] || "dot";
  return "dot";
}

// Label colours: the dark page passes light text with a dark outline; the light report
// keeps vis-network's default dark text (and dark text inside the light file boxes).
function graphNodeFont(node, colors) {
  if (node.kind === "file") return { color: colors.fileText || "#1c1c1c" };
  if (!colors.text) return undefined;
  return { color: colors.text, strokeWidth: 3, strokeColor: colors.textStroke };
}

// Draw one graph into its container, replacing what was there.
function drawGraph(containerId, graph, colors, showEdgeLabels) {
  const nodes = graph.nodes.map((n) => ({
    id: n.id,
    label: n.label,
    title: graphTooltip(n.title || n.label),
    color: n.kind === "file" && colors.fileBorder
      ? { background: graphNodeColor(n, colors), border: colors.fileBorder }
      : graphNodeColor(n, colors),
    shape: graphNodeShape(n, colors),
    size: GRAPH_NODE_SIZES[n.kind] || 10,
    font: graphNodeFont(n, colors),
  }));
  const edges = graph.edges.map((e, index) => ({
    id: index,
    from: e.source,
    to: e.target,
    label: showEdgeLabels ? e.label : undefined,
    title: e.title ? graphTooltip(e.title) : undefined,
  }));
  const options = {
    layout: { randomSeed: 7, improvedLayout: nodes.length <= 150 },
    physics: { stabilization: { iterations: 250 }, barnesHut: { springLength: 110 } },
    edges: {
      arrows: "to",
      color: colors.edge,
      smooth: false,
      font: colors.edgeText
        ? { size: 10, align: "middle", color: colors.edgeText, strokeWidth: 3, strokeColor: colors.textStroke }
        : { size: 10, align: "middle" },
    },
    nodes: { font: { size: 12 } },
    interaction: { hover: true, tooltipDelay: 150 },
  };
  if (graphNetworks[containerId]) graphNetworks[containerId].destroy();
  const container = document.getElementById(containerId);
  const network = new vis.Network(container, { nodes: nodes, edges: edges }, options);
  // Physics only arranges the nodes once; after that they stay where they are (or are dragged).
  network.once("stabilizationIterationsDone", () => network.setOptions({ physics: false }));
  graphNetworks[containerId] = network;
}

// Fill the project filter and draw both graphs. Above bigGraphNodes nodes the graphs open on
// the first project, because drawing everything at once can take a long time.
function showGraphs(graphs, colors, bigGraphNodes) {
  const select = document.getElementById("graph-project");
  const note = document.getElementById("graph-note");
  const projectIds = graphs.project.nodes.filter((n) => n.kind === "project").map((n) => n.projects[0]);
  select.replaceChildren(
    new Option("All projects", ""),
    ...projectIds.map((id) => new Option(id, id)),
  );
  const total = Math.max(graphs.project.nodes.length, graphs.evidence.nodes.length);
  note.textContent = "";
  if (total > bigGraphNodes && projectIds.length > 0) {
    select.selectedIndex = 1;
    note.textContent =
      `This repository's graphs have up to ${total} nodes, so one project is shown at a ` +
      `time. "All projects" can be slow.`;
  }
  const show = () => {
    drawGraph("project-graph", graphPart(graphs.project, select.value), colors, false);
    drawGraph("evidence-graph", graphPart(graphs.evidence, select.value), colors, true);
  };
  select.onchange = show; // assigned (not added), so a second analysis replaces the handler
  show();
}
