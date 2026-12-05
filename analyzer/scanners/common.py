"""Pieces shared by the import scanners (Python and JavaScript/TypeScript)."""

from dataclasses import dataclass, field

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.common import redact


@dataclass
class ScanResult:
    """What scanning one file gave: clues, problems, and dynamic imports with computed names."""

    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    unknown_dynamic: int = 0


def observed_evidence(
    name: str,
    location: str,
    line: int,
    line_text: str,
    tags: list[str],
    path: str,
    project: Project,
    is_test: bool,
    source_type: str,
    cell: int | None = None,
) -> Evidence:
    """One 'observed' Evidence: the package name, and the module or specifier as written in
    location. Imports in test files get scope 'test' and the tag 'test'."""
    return Evidence(
        kind="observed",
        raw_name=name,
        version_spec="",
        file_path=path,
        line=line,
        line_text=redact(line_text.strip()),
        project_id=project.id,
        scope="test" if is_test else "",
        source_type=source_type,
        tags=[*tags, *(["test"] if is_test else [])],
        location=location,
        cell=cell,
    )


def dynamic_issue(path: str, places: list[str]) -> Issue:
    """DYNAMIC_IMPORT_UNKNOWN: an import whose module name is computed while the code runs."""
    return Issue(
        code="DYNAMIC_IMPORT_UNKNOWN",
        severity="info",
        file=path,
        message=f"{path}: {len(places)} dynamic import(s) with a computed module name "
        f"({', '.join(places)}); the modules they load can't be known without running the code.",
        hint="Packages loaded this way may show as not observed.",
    )
