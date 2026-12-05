"""Tests for the summary block and the overall analysis confidence (spec 5.12)."""

from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.config import AnalysisConfig
from analyzer.models import (
    ApiUsage,
    Dependency,
    Discovery,
    Issue,
    NotAnalyzed,
    Observation,
    Project,
)
from analyzer.pipeline import analyze
from analyzer.summary import HIGH_REASON, build_summary, overall_confidence

URL = "https://github.com/octo/demo"
USAGE = ApiUsage(has_token=False, calls_used=3, remaining=57, limit=60, resets_at=None)


def discovery(selected: int = 2, total: int = 2, not_analyzed: int = 0) -> Discovery:
    """A Discovery with the given source-file counts and unsupported files."""
    return Discovery(
        monorepo=False,
        monorepo_reason="One project.",
        repo_docker_files=[],
        not_analyzed=[NotAnalyzed(f"f{i}.cfg", "unsupported") for i in range(not_analyzed)],
        source_files_total=total,
        source_files_selected=selected,
        files_total=5,
        files_used=4,
        files_skipped=0,
        files_other=1,
        log=[],
    )


def dep(name: str, confidence: str = "High", status: str = "Declared and observed") -> Dependency:
    """A dependency row with just what the summary looks at."""
    return Dependency(
        name=name,
        ecosystem="python",
        project_id="python:.",
        scopes=["runtime"],
        status=status,
        observed=True,
        version_certainty="exact",
        version_source="lockfile",
        resolved_version="1.0",
        declared_specs=["==1.0"],
        evidence=[],
        confidence=confidence,
    )


def obs(code: str, severity: str, project: str = "python:.") -> Observation:
    """An observation about a whole project."""
    return Observation(code, severity, project, None, "message")


def overall(
    dependencies: list[Dependency] | None = None,
    *,
    disc: Discovery | None = None,
    observations: list[Observation] | None = None,
    issues: list[Issue] | None = None,
    config: AnalysisConfig | None = None,
    missed: list[str] | None = None,
    truncated: bool = False,
):
    """overall_confidence() with harmless defaults (four High rows, nothing limiting)."""
    return overall_confidence(
        disc or discovery(),
        [dep(n) for n in "abcd"] if dependencies is None else dependencies,
        observations or [],
        issues or [],
        config or AnalysisConfig(),
        missed or [],
        truncated,
    )


# --- overall confidence ----------------------------------------------------------------------


def test_high_when_nothing_limits_the_result() -> None:
    """With no trigger the level is High, and the reason says nothing lowered it."""
    result = overall()
    assert (result.level, result.reasons) == ("High", [HIGH_REASON])


def test_high_with_no_dependencies() -> None:
    """An empty result is not 'more than 25% Low' (no division by zero)."""
    assert overall([]).level == "High"


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"config": AnalysisConfig(analyze_imports=False)}, "Import analysis is turned off"),
        ({"truncated": True}, "GitHub's file list was truncated"),
        ({"missed": ["a.txt", "b.txt"]}, "INCOMPLETE: 2 file(s) could not be downloaded."),
    ],
)
def test_low_triggers(kwargs: dict, reason: str) -> None:
    """Imports off, a truncated tree or missed files make the whole result Low."""
    result = overall(**kwargs)
    assert result.level == "Low"
    assert result.reasons[0].startswith(reason)


def test_low_share_counts_low_and_unable_rows() -> None:
    """More than 25% Low or 'Unable to determine' rows → Low; exactly 25% is not enough."""
    rows = [dep("a"), dep("b"), dep("c"), dep("d", "Low")]
    assert overall(rows).level == "High"  # 1 of 4 = 25%
    rows += [dep("e", "Medium", "Unable to determine")]
    result = overall(rows)  # 2 of 5 = 40%
    assert result.level == "Low"
    assert result.reasons == [
        "2 of 5 dependencies (40%) have Low confidence or could not be determined (more than 25%)."
    ]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        (
            {"disc": discovery(selected=500, total=812)},
            "Source-file limit reached: 500 of 812 source files were scanned.",
        ),
        (
            {"issues": [Issue("FILE_TOO_LARGE", "warning", "big.lock", "m", "h")] * 2},
            "1 file(s) were skipped (too large or not text).",
        ),
        (
            {"disc": discovery(not_analyzed=2)},
            "2 file(s) were found but their format is not supported.",
        ),
        (
            {"observations": [obs("OBS-02", "warning", "python:b"), obs("OBS-02", "warning")]},
            "2 project(s) have no lockfile (python:., python:b), so installed versions can vary.",
        ),
    ],
)
def test_medium_triggers(kwargs: dict, reason: str) -> None:
    """Each Medium trigger lowers High to Medium and says why."""
    result = overall(**kwargs)
    assert (result.level, result.reasons) == ("Medium", [reason])


def test_info_no_lockfile_and_other_issues_do_not_lower() -> None:
    """An info OBS-02 (everything pinned) and unrelated issues leave the result High."""
    result = overall(
        observations=[obs("OBS-02", "info"), obs("OBS-05", "warning")],
        issues=[Issue("PARSE_ERROR", "warning", "x.txt", "m", "h")],
    )
    assert result.level == "High"


def test_low_lists_medium_reasons_too() -> None:
    """When Low, the Medium reasons are listed after the Low ones."""
    result = overall(truncated=True, disc=discovery(not_analyzed=1))
    assert result.level == "Low"
    assert len(result.reasons) == 2
    assert "truncated" in result.reasons[0]
    assert "not supported" in result.reasons[1]


# --- the summary block ------------------------------------------------------------------------


def test_build_summary_counts() -> None:
    """Counts by status, confidence and severity; only Python/Node folders count as projects."""
    projects = [
        Project(id="python:.", path=".", ecosystem="python"),
        Project(id="infrastructure:.", path=".", ecosystem="docker"),
    ]
    rows = [dep("a"), dep("b", "Low", "Declared but not observed"), dep("c", "Medium")]
    summary = build_summary(
        projects,
        discovery(),
        rows,
        [obs("OBS-02", "info"), obs("OBS-05", "warning"), obs("OBS-07", "warning")],
        [],
        AnalysisConfig(),
        USAGE,
        [],
        False,
    )
    assert summary.project_types == ["docker", "python"]
    assert summary.project_count == 1
    assert summary.dependency_count == 3
    assert summary.by_status == {"Declared and observed": 2, "Declared but not observed": 1}
    assert list(summary.by_confidence.items()) == [("High", 1), ("Medium", 1), ("Low", 1)]
    assert list(summary.observations.items()) == [("warning", 2), ("info", 1)]
    assert (summary.files_total, summary.files_examined, summary.files_other) == (5, 4, 1)
    assert (summary.source_files_total, summary.source_files_scanned) == (2, 2)
    assert summary.api_usage == USAGE
    assert summary.incomplete is False
    assert summary.overall_confidence.level == "Low"  # 1 of 3 rows is Low (33%)


def test_zero_counts_are_left_out() -> None:
    """Confidence levels and severities with no rows are not listed."""
    summary = build_summary(
        [], discovery(), [dep("a")], [], [], AnalysisConfig(), USAGE, ["gone.txt"], False
    )
    assert summary.by_confidence == {"High": 1}
    assert summary.observations == {}
    assert summary.incomplete is True
    assert summary.missed_files == ["gone.txt"]


@pytest.mark.parametrize(
    ("repo", "types", "projects", "monorepo", "level"),
    [
        (FIXTURE_REPOS / "python_basic", ["python"], 1, False, "Low"),
        (FIXTURE_REPOS / "mixed_monorepo", ["docker", "node", "python"], 4, True, "Medium"),
        (FIXTURE_REPOS / "node_full", ["node"], 7, True, "Low"),
    ],
)
def test_summary_end_to_end(
    repo: Path, types: list[str], projects: int, monorepo: bool, level: str
) -> None:
    """analyze() fills the summary from the fixture repos."""
    summary = analyze(URL, client=FakeGitHubClient(repo)).summary
    assert summary.project_types == types
    assert summary.project_count == projects
    assert summary.monorepo is monorepo
    assert summary.overall_confidence.level == level
    assert summary.api_usage.calls_used == 3


def test_low_share_shows_a_decimal_near_the_limit() -> None:
    """17 of 67 is 25.4%: shown as 25.4%, not a rounded 25% that seems below the limit."""
    rows = [dep(f"low{i}", "Low") for i in range(17)] + [dep(f"ok{i}") for i in range(50)]
    assert overall(rows).reasons[0].startswith("17 of 67 dependencies (25.4%)")
