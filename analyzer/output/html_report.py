"""The self-contained HTML report, report.html (spec 5.12).

"Self-contained" means the file needs nothing else: its CSS, the vis-network library and the
graph data all sit inside it, so it opens offline, e.g. as an e-mail attachment.

Safety: names, line texts and file paths come from the analyzed repository, which anyone can
write. Jinja2 escapes every value (autoescape), so '<script>' in a package name shows as text.
The graph data goes into a <script> block through Jinja's 'tojson', which also escapes '<',
'>' and '&', so a '</script>' inside a name cannot end the block early. Only our own files
(the CSS and vis-network) are inserted unescaped, after checking they contain no '</script'.
"""

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from analyzer.confidence import (
    BANDS,
    HIGH,
    LOW,
    MEDIUM,
    POINTS_CONSISTENT,
    POINTS_DECLARED,
    POINTS_INDIRECT,
    POINTS_LOCKFILE,
    POINTS_PIN,
    POINTS_RANGE,
    POINTS_STATIC,
)
from analyzer.models import AnalysisResult
from analyzer.output.json_writer import result_to_dict
from analyzer.output.palette import (
    DARK_EDGE_COLOR,
    DARK_KIND_COLORS,
    DARK_STATUS_COLORS,
    DARK_TEXT,
    DARK_UNKNOWN_COLOR,
    EDGE_COLOR,
    KIND_COLORS,
    SHAPE_SYMBOLS,
    STATUS_COLORS,
    STATUS_SHAPES,
    UNKNOWN_COLOR,
)
from analyzer.reconcile import NOTE_NOT_PROOF

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
TEMPLATE_NAME = "report.html.j2"
STYLESHEET = ROOT / "static" / "report.css"
VIS_NETWORK = ROOT / "static" / "vendor" / "vis-network.min.js"
GRAPHS_SCRIPT = ROOT / "static" / "graphs.js"  # shared with the analyzer page
REPORT_FILE_NAME = "report.html"
BIG_GRAPH_NODES = 400  # above this, the interactive graphs open on one project, not all
SCORING = [
    ("Declared in a manifest (or a Dockerfile / Compose file)", POINTS_DECLARED),
    ("Version from a lockfile, or an image digest", POINTS_LOCKFILE),
    ("Exact pin in the manifest (also a git commit or a constraints-file pin)", POINTS_PIN),
    ("Version range in the manifest, or an image tag", POINTS_RANGE),
    ("Observed: a static import in the source code, or a container image in use", POINTS_STATIC),
    ("Observed indirectly: a dynamic import, a package.json script or used types", POINTS_INDIRECT),
    ("Consistent: no version conflict between the clues", POINTS_CONSISTENT),
]
LEVEL_RULES = [
    (HIGH, "declared, an exact lockfile version (or image digest), observed and no conflict"),
    (MEDIUM, "everything between High and Low"),
    (
        LOW,
        "observed only (not declared), import-name mapping uncertain, no version evidence, "
        "or a version conflict",
    ),
]

environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)


def own_file(path: Path) -> str:
    """Read one of our own files for inlining; refuse it if it could end a <script>/<style>."""
    text = path.read_text(encoding="utf-8")
    lowered = text.lower()
    if "</script" in lowered or "</style" in lowered:
        raise ValueError(f"{path.name} cannot be inlined: it contains a closing tag")
    return text


def graph_colors(theme: str = "light") -> dict[str, Any]:
    """The colours and status shapes the graph script uses: "light" for report.html, "dark"
    for the analyzer page (which also gets light label colours)."""
    if theme == "dark":
        return {
            "status": DARK_STATUS_COLORS,
            "kind": DARK_KIND_COLORS,
            "unknown": DARK_UNKNOWN_COLOR,
            "edge": DARK_EDGE_COLOR,
            "shapes": STATUS_SHAPES,
            "symbols": status_symbols(),
            **DARK_TEXT,
        }
    return {
        "status": STATUS_COLORS,
        "kind": KIND_COLORS,
        "unknown": UNKNOWN_COLOR,
        "edge": EDGE_COLOR,
        "shapes": STATUS_SHAPES,
        "symbols": status_symbols(),
    }


def status_symbols() -> dict[str, str]:
    """Each status's shape as a text symbol (● ◆ ▲ ★ ■ ⬢) for legends and tables."""
    return {status: SHAPE_SYMBOLS[shape] for status, shape in STATUS_SHAPES.items()}


def report_context(result: AnalysisResult, images: list[str]) -> dict[str, Any]:
    """Everything the template needs."""
    data = result_to_dict(result)
    return {
        "data": data,
        "graphs": data["graphs"],
        "scoring": SCORING,
        "bands": [(level, *BANDS[level]) for level in (HIGH, MEDIUM, LOW)],
        "level_rules": LEVEL_RULES,
        "not_proof": NOTE_NOT_PROOF,
        "images": images,
        "colors": graph_colors(),
        "big_graph_nodes": BIG_GRAPH_NODES,
        "stylesheet": own_file(STYLESHEET),
        "vis_network": own_file(VIS_NETWORK),
        "graphs_script": own_file(GRAPHS_SCRIPT),
    }


def render_report(result: AnalysisResult, images: list[str]) -> str:
    """The report's HTML text. images: the picture files saved next to it (named in the text)."""
    return environment.get_template(TEMPLATE_NAME).render(report_context(result, images))


def write_report(result: AnalysisResult, folder: Path, images: list[str]) -> Path:
    """Write report.html into folder; return its path."""
    path = folder / REPORT_FILE_NAME
    path.write_text(render_report(result, images), encoding="utf-8")
    return path
