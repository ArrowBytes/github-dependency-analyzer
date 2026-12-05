"""Colours shared by the graph images and the HTML report, so both always match.

Dependency nodes are coloured by their status; repository, project and file nodes by kind.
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
    STATUS_DECLARED_OBSERVED: "#2e7d32",  # green
    STATUS_DECLARED_NOT_OBSERVED: "#f9a825",  # amber
    STATUS_OBSERVED_NOT_DECLARED: "#c62828",  # red
    STATUS_CONFLICTING: "#6a1b9a",  # purple
    STATUS_INFRASTRUCTURE: "#1565c0",  # blue
    STATUS_UNABLE: "#9e9e9e",  # grey
}
KIND_COLORS = {
    "repository": "#263238",
    "project": "#607d8b",
    "file": "#b0bec5",
}
UNKNOWN_COLOR = "#9e9e9e"
EDGE_COLOR = "#90a4ae"


def node_color(kind: str, status: str) -> str:
    """The fill colour of a node: by status for dependencies, by kind otherwise."""
    if kind == "dependency":
        return STATUS_COLORS.get(status, UNKNOWN_COLOR)
    return KIND_COLORS.get(kind, UNKNOWN_COLOR)
