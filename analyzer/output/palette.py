"""Colours shared by the graph images and the HTML report, so both always match.

Dependency nodes are coloured by their status; repository, project and file nodes by kind.
Each status also has its own node shape (STATUS_SHAPES), so colour is never the only clue.

Two sets with the same meanings: STATUS_COLORS for white backgrounds (report.html, the
PNG/SVG images) and DARK_STATUS_COLORS for the dark analyzer page (card colour #161a21).
Both were chosen with a palette checker: every colour is at least 3:1 against its
background, and neighbouring legend colours stay apart for colour-blind readers. Green
next to amber cannot pass that check, so amber means "conflicting" and violet "declared but
not observed" (owner's choice: green keeps meaning "good").
"""

from analyzer.reconcile import (
    STATUS_CONFLICTING,
    STATUS_DECLARED_NOT_OBSERVED,
    STATUS_DECLARED_OBSERVED,
    STATUS_INFRASTRUCTURE,
    STATUS_OBSERVED_NOT_DECLARED,
    STATUS_UNABLE,
)

STATUS_COLORS = {
    STATUS_DECLARED_OBSERVED: "#008a17",  # green
    STATUS_DECLARED_NOT_OBSERVED: "#6a4ce2",  # violet
    STATUS_OBSERVED_NOT_DECLARED: "#d6336c",  # magenta
    STATUS_CONFLICTING: "#c98500",  # amber
    STATUS_INFRASTRUCTURE: "#257de0",  # blue
    STATUS_UNABLE: "#7b8494",  # grey (3.8:1 on white)
}
DARK_STATUS_COLORS = {
    STATUS_DECLARED_OBSERVED: "#0aac23",  # green
    STATUS_DECLARED_NOT_OBSERVED: "#9887ef",  # violet
    STATUS_OBSERVED_NOT_DECLARED: "#e24d8b",  # magenta
    STATUS_CONFLICTING: "#d28e05",  # amber
    STATUS_INFRASTRUCTURE: "#338ced",  # blue
    STATUS_UNABLE: "#8a93a3",  # grey (5.6:1 on the card colour)
}
# vis-network shape names: a second clue next to the colour (report and page; images use
# the matching matplotlib markers).
STATUS_SHAPES = {
    STATUS_DECLARED_OBSERVED: "dot",
    STATUS_DECLARED_NOT_OBSERVED: "diamond",
    STATUS_OBSERVED_NOT_DECLARED: "triangle",
    STATUS_CONFLICTING: "star",
    STATUS_INFRASTRUCTURE: "square",
    STATUS_UNABLE: "hexagon",
}
# The same shapes as text symbols, for the legend, the status badges and the status chart.
SHAPE_SYMBOLS = {
    "dot": "\u25cf",  # ●
    "diamond": "\u25c6",  # ◆
    "triangle": "\u25b2",  # ▲
    "star": "\u2605",  # ★
    "square": "\u25a0",  # ■
    "hexagon": "\u2b22",  # ⬢
}
KIND_COLORS = {
    "repository": "#263238",
    "project": "#607d8b",
    "file": "#b0bec5",
}
UNKNOWN_COLOR = "#7b8494"
EDGE_COLOR = "#90a4ae"
DARK_KIND_COLORS = {
    "repository": "#e6e9ef",
    "project": "#5b6b8c",
    "file": "#2a303a",
}
DARK_UNKNOWN_COLOR = "#8a93a3"
DARK_EDGE_COLOR = "#4a5363"
DARK_TEXT = {
    "text": "#e6e9ef",  # node labels
    "textStroke": "#161a21",  # outline around labels, so they stay readable over edges
    "fileText": "#e6e9ef",
    "fileBorder": "#4a5363",
    "edgeText": "#98a2b3",
}


def node_color(kind: str, status: str) -> str:
    """The fill colour of a node: by status for dependencies, by kind otherwise."""
    if kind == "dependency":
        return STATUS_COLORS.get(status, UNKNOWN_COLOR)
    return KIND_COLORS.get(kind, UNKNOWN_COLOR)
