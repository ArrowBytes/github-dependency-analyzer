"""Tests for the graph colours (analyzer/output/palette.py), above all the dark page's set."""

from analyzer.output.html_report import graph_colors
from analyzer.output.palette import (
    DARK_STATUS_COLORS,
    SHAPE_SYMBOLS,
    STATUS_COLORS,
    STATUS_SHAPES,
)

CARD_COLOR = "#161a21"  # --surface in static/style.css: the graph box and chart cards
PAGE_COLOR = "#0f1217"  # --bg in static/style.css


def luminance(hex_color: str) -> float:
    """Relative luminance (WCAG 2): how bright a colour looks, 0 = black, 1 = white."""
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio between two colours (1 = same, 21 = black on white)."""
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_dark_palette_covers_every_status() -> None:
    """The dark page has a colour, a shape and a symbol for every status the light set has."""
    assert set(DARK_STATUS_COLORS) == set(STATUS_COLORS) == set(STATUS_SHAPES)
    assert list(DARK_STATUS_COLORS) == list(STATUS_COLORS), "same legend order in both themes"
    assert set(STATUS_SHAPES.values()) <= set(SHAPE_SYMBOLS)


def test_every_status_has_its_own_shape_and_colour() -> None:
    """Two statuses never share a shape or a colour (shape is the clue besides colour)."""
    assert len(set(STATUS_SHAPES.values())) == len(STATUS_SHAPES)
    assert len(set(DARK_STATUS_COLORS.values())) == len(DARK_STATUS_COLORS)


def test_dark_status_colours_stand_out_on_the_dark_page() -> None:
    """Every dark status colour reaches 3:1 against the card and page backgrounds (the
    minimum for coloured marks), so no node or bar fades into the background."""
    for status, color in DARK_STATUS_COLORS.items():
        assert contrast(color, CARD_COLOR) >= 3, status
        assert contrast(color, PAGE_COLOR) >= 3, status


def test_page_and_report_get_their_own_colours() -> None:
    """The dark page gets the dark set plus light label colours; the light report gets the
    light set. Both get the same status shapes and symbols."""
    dark = graph_colors("dark")
    light = graph_colors()
    assert dark["status"] == DARK_STATUS_COLORS
    assert light["status"] == STATUS_COLORS
    assert dark["shapes"] == light["shapes"] == STATUS_SHAPES
    assert dark["symbols"] == light["symbols"]
    assert dark["text"] and dark["textStroke"] == CARD_COLOR
    assert "text" not in light, "the light report keeps vis-network's dark label text"


def test_light_status_colours_stand_out_on_white() -> None:
    """Every light status colour (report, images) reaches 3:1 on white."""
    for status, color in STATUS_COLORS.items():
        assert contrast(color, "#ffffff") >= 3, status


def test_both_themes_mean_the_same() -> None:
    """Light and dark sets use the same hue for each status (green = declared and observed,
    amber = conflicting, ...), so the page and the report can be read the same way."""
    hues = {
        "#008a17": "green",
        "#0aac23": "green",
        "#6a4ce2": "violet",
        "#9887ef": "violet",
        "#d6336c": "magenta",
        "#e24d8b": "magenta",
        "#c98500": "amber",
        "#d28e05": "amber",
        "#257de0": "blue",
        "#338ced": "blue",
        "#7b8494": "grey",
        "#8a93a3": "grey",
    }
    for status in STATUS_COLORS:
        assert hues[STATUS_COLORS[status]] == hues[DARK_STATUS_COLORS[status]], status
