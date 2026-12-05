"""Tests for the confidence level + score (spec 5.10): each level rule and each band edge."""

import pytest

from analyzer.confidence import BANDS, Facts, confidence_of


def facts(
    declared: bool = True,
    certainty: str = "exact",
    source: str = "lockfile",
    observed_by: str = "import",
    conflict: bool = False,
    uncertain: bool = False,
) -> Facts:
    """Facts for the best case (High 100) unless told otherwise."""
    return Facts(declared, certainty, source, observed_by, conflict, uncertain)


CASES = [
    # (description, facts, level, score, breakdown)
    (
        "everything → High 100",
        facts(),
        "High",
        100,
        "High 100 = declared 30 + lockfile 30 + imported 30 + consistent 10",
    ),
    (
        "High's lowest: script only → 85",
        facts(observed_by="script"),
        "High",
        85,
        "High 85 = declared 30 + lockfile 30 + script 15 + consistent 10",
    ),
    (
        "types used count as observed",
        facts(observed_by="types"),
        "High",
        85,
        "High 85 = declared 30 + lockfile 30 + types used 15 + consistent 10",
    ),
    (
        "range + import → 80, capped at Medium 79",
        facts(certainty="constrained", source="range in manifest"),
        "Medium",
        79,
        "Medium 79 = declared 30 + range 10 + imported 30 + consistent 10 = 80 "
        "(no lockfile version → capped at Medium)",
    ),
    (
        "pin + import → 85, capped at Medium 79",
        facts(source="pinned in manifest"),
        "Medium",
        79,
        "Medium 79 = declared 30 + pin 15 + imported 30 + consistent 10 = 85 "
        "(no lockfile version → capped at Medium)",
    ),
    (
        "git commit counts as a pin",
        facts(source="git commit", observed_by=""),
        "Medium",
        55,
        "Medium 55 = declared 30 + pin 15 + consistent 10 (no lockfile version)",
    ),
    (
        "lockfile, not observed → Medium 70",
        facts(observed_by=""),
        "Medium",
        70,
        "Medium 70 = declared 30 + lockfile 30 + consistent 10 (not observed)",
    ),
    (
        "lockfile, dynamic import only → 85, capped at Medium 79",
        facts(observed_by="dynamic"),
        "Medium",
        79,
        "Medium 79 = declared 30 + lockfile 30 + dynamic import 15 + consistent 10 = 85 "
        "(only a dynamic import → capped at Medium)",
    ),
    (
        "Medium's lowest: range, not observed → 50",
        facts(certainty="constrained", source="range in manifest", observed_by=""),
        "Medium",
        50,
        "Medium 50 = declared 30 + range 10 + consistent 10 (no lockfile version)",
    ),
    (
        "no version evidence → 70, capped at Low 49",
        facts(certainty="unbounded", source="none"),
        "Low",
        49,
        "Low 49 = declared 30 + imported 30 + consistent 10 = 70 "
        "(no version evidence → capped at Low)",
    ),
    (
        "unknown version (workspace package) is Low",
        facts(certainty="unknown", source="workspace package", observed_by=""),
        "Low",
        40,
        "Low 40 = declared 30 + consistent 10 (no version evidence)",
    ),
    (
        "observed only → Low 40",
        facts(declared=False, certainty="unbounded", source="none"),
        "Low",
        40,
        "Low 40 = imported 30 + consistent 10 (not declared)",
    ),
    (
        "observed only, version from a lockfile → 70, capped at Low 49",
        facts(declared=False),
        "Low",
        49,
        "Low 49 = lockfile 30 + imported 30 + consistent 10 = 70 (not declared → capped at Low)",
    ),
    (
        "a conflict → Low, no 'consistent' points",
        facts(certainty="conflicting", source="conflict", conflict=True),
        "Low",
        49,
        "Low 49 = declared 30 + imported 30 = 60 (conflict → capped at Low)",
    ),
    (
        "dynamic only, not declared → Low 25",
        facts(declared=False, certainty="unbounded", source="none", observed_by="dynamic"),
        "Low",
        25,
        "Low 25 = dynamic import 15 + consistent 10 (not declared)",
    ),
    (
        "mapping uncertain is Low (even if it were declared)",
        facts(uncertain=True),
        "Low",
        49,
        "Low 49 = declared 30 + lockfile 30 + imported 30 + consistent 10 = 100 "
        "(mapping uncertain → capped at Low)",
    ),
    (
        "image with a digest → High 100",
        facts(source="image digest", observed_by="image"),
        "High",
        100,
        "High 100 = declared 30 + digest 30 + image in use 30 + consistent 10",
    ),
    (
        "image with a tag → Medium 79",
        facts(certainty="constrained", source="image tag", observed_by="image"),
        "Medium",
        79,
        "Medium 79 = declared 30 + tag 10 + image in use 30 + consistent 10 = 80 "
        "(no digest → capped at Medium)",
    ),
    (
        "image 'latest' → Low 49",
        facts(certainty="unbounded", source="latest tag", observed_by="image"),
        "Low",
        49,
        "Low 49 = declared 30 + image in use 30 + consistent 10 = 70 "
        "(no version evidence → capped at Low)",
    ),
]


@pytest.mark.parametrize(
    ("given", "level", "score", "breakdown"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_confidence(given: Facts, level: str, score: int, breakdown: str) -> None:
    """Level, clamped score and the sentence that explains them."""
    result = confidence_of(given)
    assert (result.level, result.score, result.breakdown) == (level, score, breakdown)
    low, high = BANDS[level]
    assert low <= result.score <= high


def test_points_are_kept_for_the_report() -> None:
    """The points that make up the score are stored too (before clamping)."""
    result = confidence_of(facts(certainty="constrained", source="range in manifest"))
    assert result.points == {"declared": 30, "range": 10, "imported": 30, "consistent": 10}


def test_nothing_at_all() -> None:
    """No clue at all still gives a readable sentence (a conflict with nothing else)."""
    result = confidence_of(facts(False, "conflicting", "conflict", "", conflict=True))
    assert (result.level, result.score, result.breakdown) == (
        "Low",
        0,
        "Low 0 = nothing (conflict)",
    )
