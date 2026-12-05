"""The summary block and the overall analysis confidence (spec 5.12).

Overall confidence starts at High and is lowered by what limits the whole result:

- Low when imports were not analyzed, GitHub's file list was truncated, a file could not be
  downloaded (INCOMPLETE), or more than 25% of the dependency rows are Low confidence or
  'Unable to determine';
- Medium when the source-file limit was reached, files were skipped (too large, not text),
  files were found but not analyzed (unsupported format), or a project has no lockfile and
  not every package is pinned (an OBS-02 warning).

Owner decision: the spec says "Medium on any limitation", but the import-matching note is
a limitation on almost every run, so these explicit triggers are used instead. The reasons
are always listed (for High: that none of them applies).
"""

from collections import Counter

from analyzer.confidence import HIGH, LOW, MEDIUM
from analyzer.config import AnalysisConfig
from analyzer.models import (
    ApiUsage,
    Dependency,
    Discovery,
    Issue,
    Observation,
    OverallConfidence,
    Project,
    Summary,
)
from analyzer.reconcile import STATUS_UNABLE

LOW_SHARE = 0.25  # more than this share of Low / unable rows → overall Low
SKIPPED_FILE_CODES = frozenset({"FILE_TOO_LARGE", "NOT_TEXT"})
HIGH_REASON = (
    "Nothing lowers it: imports were analyzed, every file was read, no limit was reached and "
    "every project's versions are locked or pinned."
)


def build_summary(
    projects: list[Project],
    discovery: Discovery,
    dependencies: list[Dependency],
    observations: list[Observation],
    issues: list[Issue],
    config: AnalysisConfig,
    api_usage: ApiUsage,
    missed_files: list[str],
    tree_truncated: bool,
) -> Summary:
    """Count everything and decide the overall confidence."""
    real = [project for project in projects if project.ecosystem in ("python", "node")]
    types = {project.ecosystem for project in projects}
    types |= {dependency.ecosystem for dependency in dependencies}
    return Summary(
        project_types=sorted(types),
        project_count=len(real),
        monorepo=discovery.monorepo,
        monorepo_reason=discovery.monorepo_reason,
        files_total=discovery.files_total,
        files_examined=discovery.files_used,
        files_skipped=discovery.files_skipped,
        files_other=discovery.files_other,
        source_files_total=discovery.source_files_total,
        source_files_scanned=discovery.source_files_selected,
        dependency_count=len(dependencies),
        by_status=dict(sorted(Counter(d.status for d in dependencies).items())),
        by_confidence={
            level: count
            for level in (HIGH, MEDIUM, LOW)
            if (count := sum(d.confidence == level for d in dependencies))
        },
        observations={
            severity: count
            for severity in ("warning", "info")
            if (count := sum(o.severity == severity for o in observations))
        },
        overall_confidence=overall_confidence(
            discovery, dependencies, observations, issues, config, missed_files, tree_truncated
        ),
        api_usage=api_usage,
        incomplete=bool(missed_files),
        missed_files=missed_files,
    )


def overall_confidence(
    discovery: Discovery,
    dependencies: list[Dependency],
    observations: list[Observation],
    issues: list[Issue],
    config: AnalysisConfig,
    missed_files: list[str],
    tree_truncated: bool,
) -> OverallConfidence:
    """High, lowered to Medium or Low by the triggers in the module docstring."""
    low = low_reasons(dependencies, config, missed_files, tree_truncated)
    medium = medium_reasons(discovery, observations, issues)
    if low:
        return OverallConfidence(LOW, low + medium)
    if medium:
        return OverallConfidence(MEDIUM, medium)
    return OverallConfidence(HIGH, [HIGH_REASON])


def low_reasons(
    dependencies: list[Dependency],
    config: AnalysisConfig,
    missed_files: list[str],
    tree_truncated: bool,
) -> list[str]:
    """The reasons that make the whole result Low."""
    reasons: list[str] = []
    if not config.analyze_imports:
        reasons.append("Import analysis is turned off, so no dependency can be confirmed as used.")
    if tree_truncated:
        reasons.append("GitHub's file list was truncated, so some files were never seen.")
    if missed_files:
        reasons.append(f"INCOMPLETE: {len(missed_files)} file(s) could not be downloaded.")
    weak = sum(d.confidence == LOW or d.status == STATUS_UNABLE for d in dependencies)
    if dependencies and weak / len(dependencies) > LOW_SHARE:
        share = f"{100 * weak / len(dependencies):.1f}".removesuffix(".0")  # 25.4, not 25
        reasons.append(
            f"{weak} of {len(dependencies)} dependencies ({share}%) have Low confidence or "
            "could not be determined (more than 25%)."
        )
    return reasons


def medium_reasons(
    discovery: Discovery, observations: list[Observation], issues: list[Issue]
) -> list[str]:
    """The reasons that lower the whole result to Medium."""
    reasons: list[str] = []
    if discovery.source_files_selected < discovery.source_files_total:
        reasons.append(
            f"Source-file limit reached: {discovery.source_files_selected} of "
            f"{discovery.source_files_total} source files were scanned."
        )
    skipped = sorted({issue.file for issue in issues if issue.code in SKIPPED_FILE_CODES})
    if skipped:
        reasons.append(f"{len(skipped)} file(s) were skipped (too large or not text).")
    if discovery.not_analyzed:
        reasons.append(
            f"{len(discovery.not_analyzed)} file(s) were found but their format is not supported."
        )
    unlocked = sorted(
        {o.project_id for o in observations if o.code == "OBS-02" and o.severity == "warning"}
    )
    if unlocked:
        reasons.append(
            f"{len(unlocked)} project(s) have no lockfile ({', '.join(unlocked)}), so installed "
            "versions can vary."
        )
    return reasons
