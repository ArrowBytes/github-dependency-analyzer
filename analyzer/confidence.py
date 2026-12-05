"""Confidence of one dependency (spec 5.10): a level (High / Medium / Low) and a score 0-100.

The level follows the requirements' rules:
- High: declared + an exact lockfile version + observed + no conflict.
- Low: observed only (not declared), mapping uncertain, no version evidence, or a conflict.
- Medium: everything else.

The score adds up points, then is clamped (kept inside) the level's band:

| Clue                                          | Points       |
|-----------------------------------------------|--------------|
| declared                                      | 30           |
| lockfile version / pin / range                | 30 / 15 / 10 |
| observed by a static import / dynamic import, | 30 / 15      |
| package.json script or used types             |              |
| no conflict                                   | 10           |

Bands: High 80-100, Medium 50-79, Low 0-49.

Owner decisions:
- Container images can't be imported, so a Docker/Compose image counts as "in use" by
  definition (30); its digest counts like a lockfile version (30), its tag like a range (10).
  So a digest image is High, a tagged image Medium, a 'latest' / untagged image Low.
- A pin, a git commit or a constraints-file pin is a "pin" (15).
- High needs the status "Declared and observed" (an import, a script reference, or type
  definitions whose package is imported); a package only loaded by a dynamic import can
  reach Medium at most.
- Workspace packages have no version evidence, so they are Low (with a note).
"""

from dataclasses import dataclass, field

HIGH, MEDIUM, LOW = "High", "Medium", "Low"
BANDS = {HIGH: (80, 100), MEDIUM: (50, 79), LOW: (0, 49)}
POINTS_DECLARED = 30
POINTS_LOCKFILE = 30
POINTS_PIN = 15
POINTS_RANGE = 10
POINTS_STATIC = 30
POINTS_INDIRECT = 15
POINTS_CONSISTENT = 10
# how a dependency was observed → (label in the breakdown, points)
OBSERVED_POINTS = {
    "import": ("imported", POINTS_STATIC),
    "image": ("image in use", POINTS_STATIC),
    "types": ("types used", POINTS_INDIRECT),
    "script": ("script", POINTS_INDIRECT),
    "dynamic": ("dynamic import", POINTS_INDIRECT),
}


@dataclass
class Facts:
    """What the reconciler found out about one dependency; the input of the confidence rules.

    certainty / version_source: from version_certainty() ('exact', 'lockfile', ...).
    observed_by: 'import', 'image', 'types', 'script', 'dynamic' or '' (not observed).
    """

    declared: bool
    certainty: str
    version_source: str
    observed_by: str
    conflict: bool
    uncertain: bool = False


@dataclass
class Confidence:
    """The result: level, clamped score, the points that make it up, and a sentence."""

    level: str
    score: int
    points: dict[str, int] = field(default_factory=dict)
    breakdown: str = ""


def version_points(certainty: str, version_source: str) -> tuple[str, int] | None:
    """The version part of the score: lockfile (or image digest) 30, pin 15, range 10."""
    if certainty == "exact":
        if version_source in ("lockfile", "image digest"):
            label = "digest" if version_source == "image digest" else "lockfile"
            return label, POINTS_LOCKFILE
        return "pin", POINTS_PIN
    if certainty == "constrained":
        return ("tag" if version_source == "image tag" else "range"), POINTS_RANGE
    return None


def level_of(facts: Facts) -> tuple[str, str]:
    """(level, reason it is not higher; '' for High)."""
    if facts.conflict:
        return LOW, "conflict"
    if not facts.declared:
        return LOW, "not declared"
    if facts.uncertain:
        return LOW, "mapping uncertain"
    if facts.certainty not in ("exact", "constrained"):
        return LOW, "no version evidence"
    if facts.version_source not in ("lockfile", "image digest"):
        return MEDIUM, "no digest" if facts.version_source == "image tag" else "no lockfile version"
    if facts.observed_by in ("", "dynamic"):
        reason = "only a dynamic import" if facts.observed_by == "dynamic" else "not observed"
        return MEDIUM, reason
    return HIGH, ""


def confidence_of(facts: Facts) -> Confidence:
    """Level + score + breakdown, e.g. 'Medium 79 = declared 30 + range 10 + imported 30 +
    consistent 10 = 80 (no lockfile version → capped at Medium)'."""
    points: dict[str, int] = {}
    if facts.declared:
        points["declared"] = POINTS_DECLARED
    version = version_points(facts.certainty, facts.version_source)
    if version is not None:
        points[version[0]] = version[1]
    if facts.observed_by:
        label, value = OBSERVED_POINTS[facts.observed_by]
        points[label] = value
    if not facts.conflict:
        points["consistent"] = POINTS_CONSISTENT
    level, reason = level_of(facts)
    total = sum(points.values())
    low, high = BANDS[level]
    score = min(max(total, low), high)
    parts = " + ".join(f"{label} {value}" for label, value in points.items()) or "nothing"
    text = f"{level} {score} = {parts}"
    if score != total:
        direction = "capped" if score < total else "raised"
        text += f" = {total} ({reason or 'band'} → {direction} at {level})"
    elif reason:
        text += f" ({reason})"
    return Confidence(level=level, score=score, points=points, breakdown=text)
