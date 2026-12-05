"""Download the source files discovery selected and scan them for imports (spec 5.8).

Discovery (M3) already chose which files to scan (the source-file cap and size limit) and which
of them are tests. Here they are downloaded as text, read by a scanner (never run), and turned
into 'observed' Evidence: Python files and notebooks by python_imports, JavaScript/TypeScript
files by js_imports. Node projects' tsconfig.json / jsconfig.json files are read first, so the
JS scanner knows the project's own import aliases.
"""

import functools
import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field

from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Evidence, Issue, Project
from analyzer.scanners import js_imports, python_imports, tsconfig
from analyzer.scanners.common import ScanResult

Scanner = Callable[[str, str, Project, bool], ScanResult]
JS_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
SCANNERS: dict[str, Scanner] = {
    ".py": python_imports.scan_python_file,
    ".ipynb": python_imports.scan_notebook,
    **dict.fromkeys(JS_EXTENSIONS, js_imports.scan_js_file),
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


def scanner_for(path: str) -> Scanner | None:
    """The scanner for a file, by its extension; None if there is none."""
    return SCANNERS.get(posixpath.splitext(path)[1].lower())


def scan_sources(projects: list[Project], tree: Tree, download: Downloader) -> ScannedSources:
    """Read the Node projects' import aliases, then download every selected source file once
    and scan it."""
    aliases = tsconfig.alias_patterns(projects, tree, download)
    result = ScannedSources(issues=aliases.issues, missed=aliases.missed)
    entries = {entry.path: entry for entry in tree.entries if entry.type == "blob"}
    jobs: dict[str, tuple[Project, Scanner]] = {}
    for project in projects:
        for path in project.source_files:
            scanner = scanner_for(path)
            if scanner is None:
                continue  # discovery only selects files that have a scanner
            if scanner is js_imports.scan_js_file:
                patterns = aliases.patterns.get(project.id, ())
                scanner = functools.partial(js_imports.scan_js_file, aliases=patterns)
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
