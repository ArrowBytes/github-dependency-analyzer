"""Keeps the README and the AI declaration in step with the code: every link works and every
option, error, issue and observation code the code knows is documented."""

import re
from dataclasses import fields
from pathlib import Path

import pytest

from analyzer import confidence, errors
from analyzer.config import AnalysisConfig

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = [
    path
    for path in (
        ROOT / "README.md",
        ROOT / "docs" / "AI_USAGE.md",
        ROOT / "docs" / "chat-logs" / "README.md",
    )
    if path.exists()  # docs/ is left out of the public copy (scripts/publish_public.sh)
]
README = (ROOT / "README.md").read_text(encoding="utf-8")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda path: path.name)
def test_local_links_point_to_real_files(document: Path) -> None:
    """Every relative Markdown link in the document leads to a file or folder that exists."""
    targets = [t for t in LINK.findall(document.read_text(encoding="utf-8")) if "://" not in t]
    assert targets
    for target in targets:
        assert (document.parent / target).exists(), f"{document.name}: broken link {target}"


def test_readme_sections_have_working_anchors() -> None:
    """Each '#n-...' link in the contents matches a heading."""
    headings = re.findall(r"^## (.+)$", README, flags=re.MULTILINE)
    anchors = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in headings}
    for anchor in re.findall(r"\]\(#([^)]+)\)", README):
        assert anchor in anchors, anchor


def test_every_option_is_documented() -> None:
    """The options table names every AnalysisConfig setting."""
    for option in fields(AnalysisConfig):
        assert f"| `{option.name}` |" in README, option.name


def test_every_fatal_error_is_documented() -> None:
    """The error table lists every AnalyzerError subclass with its HTTP status."""
    for error in errors.AnalyzerError.__subclasses__():
        assert f"| `{error.__name__}` | {error.http_status} |" in README, error.__name__


def test_every_issue_code_is_documented() -> None:
    """Each issue code used in the engine appears in the README."""
    codes = set()
    for path in (ROOT / "analyzer").rglob("*.py"):
        codes |= set(re.findall(r'code="([A-Z_]+)"', path.read_text(encoding="utf-8")))
    assert codes
    for code in codes:
        assert f"`{code}`" in README, code


def test_every_observation_code_is_documented() -> None:
    """OBS-01 … OBS-13 each have a row."""
    for number in range(1, 14):
        assert f"| OBS-{number:02d} |" in README


def test_scoring_points_match_the_code() -> None:
    """The README's points are the ones confidence.py uses."""
    expected = [
        confidence.POINTS_DECLARED,
        confidence.POINTS_LOCKFILE,
        confidence.POINTS_PIN,
        confidence.POINTS_RANGE,
        confidence.POINTS_STATIC,
        confidence.POINTS_INDIRECT,
        confidence.POINTS_CONSISTENT,
    ]
    table = README.split("| Clue | Points |")[1].split("\n\n")[0]
    assert [int(n) for n in re.findall(r"\| (\d+) \|", table)] == expected
    for level, (low, high) in confidence.BANDS.items():
        assert f"| **{level}** |" in README and f"| {low}–{high} |" in README


def test_config_examples_are_listed() -> None:
    """Each YAML file in config/ has a row in the README."""
    for path in (ROOT / "config").glob("*.yaml"):
        assert f"(config/{path.name})" in README, path.name
