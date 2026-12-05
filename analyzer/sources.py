"""Download the source files discovery selected and scan them for imports (spec 5.8).

Discovery (M3) already chose which files to scan (the source-file cap and size limit) and which
of them are tests. Here they are downloaded as text, read by a scanner (never run), and turned
into 'observed' Evidence. Python files and notebooks are scanned; JavaScript/TypeScript files
get their scanner in M7b and are not downloaded yet.
"""

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field

from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Evidence, Issue, Project
from analyzer.scanners import python_imports
from analyzer.scanners.python_imports import ScanResult

Scanner = Callable[[str, str, Project, bool], ScanResult]
SCANNERS: dict[str, Scanner] = {
    ".py": python_imports.scan_python_file,
    ".ipynb": python_imports.scan_notebook,
}

Downloader = Callable[[list[TreeEntry]], Downloads]


@dataclass
class ScannedSources:
    """Everything scanning gave, plus download problems and which projects were scanned."""

    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    unknown_dynamic: int = 0  # dynamic imports whose module name is computed
    scanned_projects: set[str] = field(default_factory=set)  # ids with ≥ 1 file scanned
    unscanned_files: int = 0  # selected source files without a scanner yet (JS/TS until M7b)


def scanner_for(path: str) -> Scanner | None:
    """The scanner for a file, by its extension; None if there is none yet."""
    return SCANNERS.get(posixpath.splitext(path)[1].lower())


def scan_sources(projects: list[Project], tree: Tree, download: Downloader) -> ScannedSources:
    """Download every selected source file that has a scanner, once, and scan it."""
    result = ScannedSources()
    entries = {entry.path: entry for entry in tree.entries if entry.type == "blob"}
    jobs: dict[str, tuple[Project, Scanner]] = {}
    for project in projects:
        for path in project.source_files:
            scanner = scanner_for(path)
            if scanner is None:
                result.unscanned_files += 1
            else:
                jobs[path] = (project, scanner)
    if not jobs:
        return result
    downloads = download([entries[path] for path in sorted(jobs)])
    result.issues.extend(downloads.issues)
    result.missed.extend(downloads.missed)
    for path in sorted(downloads.texts):
        project, scanner = jobs[path]
        found = scanner(path, downloads.texts[path], project, path in project.test_files)
        result.evidence.extend(found.evidence)
        result.issues.extend(found.issues)
        result.unknown_dynamic += found.unknown_dynamic
        result.scanned_projects.add(project.id)
    return result
