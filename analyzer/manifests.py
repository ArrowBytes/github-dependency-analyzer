"""Download and parse every Python dependency file discovery found (Node files: M5).

requirements files can include others with '-r' (more requirements) and '-c' (constraints).
Rule (owner decision): every file is parsed exactly once, as itself. An include only makes sure
its target is downloaded and parsed too. A target that discovery did not already list (e.g.
'-r base.in') is parsed under the project and scope of the file that included it. Includes are
collected first and the files parsed afterwards, so a '-c' target is known to be a constraints
file before it is read. A 'seen' set stops include loops.
"""

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field

from analyzer.discovery import is_requirements_file
from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Evidence, Issue, NotAnalyzed, Project
from analyzer.parsers import (
    python_locks,
    python_pipfile,
    python_pyproject,
    python_requirements,
    python_setup,
)
from analyzer.parsers.common import scope_from_name

REQUIREMENTS = "requirements"
PIPFILE = "pipfile"
PIPFILE_LOCK = "pipfile-lock"
PYPROJECT = "pyproject"
POETRY_LOCK = "poetry-lock"
UV_LOCK = "uv-lock"
SETUP_PY = "setup-py"
SETUP_CFG = "setup-cfg"
FILE_NAMES = {
    "Pipfile": PIPFILE,
    "Pipfile.lock": PIPFILE_LOCK,
    "pyproject.toml": PYPROJECT,
    "poetry.lock": POETRY_LOCK,
    "uv.lock": UV_LOCK,
    "setup.py": SETUP_PY,
    "setup.cfg": SETUP_CFG,
}
Parser = Callable[[str, str, Project], tuple[list[Evidence], list[Issue]]]
PARSERS: dict[str, Parser] = {
    PIPFILE: python_pipfile.parse,
    PIPFILE_LOCK: python_locks.parse_pipfile_lock,
    PYPROJECT: python_pyproject.parse,
    POETRY_LOCK: python_locks.parse_poetry_lock,
    UV_LOCK: python_locks.parse_uv_lock,
    SETUP_PY: python_setup.parse_setup_py,
    SETUP_CFG: python_setup.parse_setup_cfg,
}

Downloader = Callable[[list[TreeEntry]], Downloads]


@dataclass
class Job:
    """One file to parse: which parser, for which project, and how it was reached."""

    path: str
    parser: str
    project: Project
    scope: str | None = None  # None: take the scope hint from the file name
    constraint: bool = False


@dataclass
class ParsedFiles:
    """Everything parsing produced, plus download problems and unsupported sections found."""

    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    not_analyzed: list[NotAnalyzed] = field(default_factory=list)


def parser_kind(path: str) -> str | None:
    """Which parser reads this file, or None if no parser exists for it yet."""
    name = posixpath.basename(path)
    if name in FILE_NAMES:
        return FILE_NAMES[name]
    if is_requirements_file(path):
        return REQUIREMENTS
    return None


def initial_jobs(projects: list[Project]) -> dict[str, Job]:
    """A job for every manifest and lockfile of every Python project that has a parser."""
    jobs: dict[str, Job] = {}
    for project in projects:
        if project.ecosystem != "python":
            continue
        for path in project.manifests + project.lockfiles:
            kind = parser_kind(path)
            if kind is not None and path not in jobs:
                jobs[path] = Job(path, kind, project)
    return jobs


def parse_dependency_files(
    projects: list[Project], tree: Tree, download: Downloader
) -> ParsedFiles:
    """Download the projects' dependency files (following includes), then parse each once."""
    entries = {entry.path: entry for entry in tree.entries if entry.type == "blob"}
    jobs = initial_jobs(projects)
    result = ParsedFiles()
    texts: dict[str, str] = {}
    pending = sorted(jobs)
    while pending:
        downloads = download([entries[path] for path in pending])
        texts.update(downloads.texts)
        result.issues.extend(downloads.issues)
        result.missed.extend(downloads.missed)
        pending = follow_includes(pending, jobs, texts, entries, result.issues)
    for path in sorted(jobs):
        if path in texts:
            evidence, issues = run_parser(jobs[path], texts[path])
            result.evidence.extend(evidence)
            result.issues.extend(issues)
            if jobs[path].parser == PYPROJECT:
                result.not_analyzed.extend(python_pyproject.find_not_analyzed(path, texts[path]))
    return result


def follow_includes(
    paths: list[str],
    jobs: dict[str, Job],
    texts: dict[str, str],
    entries: dict[str, TreeEntry],
    issues: list[Issue],
) -> list[str]:
    """Add a job for every new -r/-c target of these files; return the paths still to download."""
    new: list[str] = []
    for path in paths:
        job = jobs[path]
        if job.parser != REQUIREMENTS or path not in texts:
            continue
        for include in python_requirements.find_includes(texts[path]):
            target = python_requirements.resolve_include(path, include)
            if isinstance(target, Issue):
                issues.append(target)
                continue
            if target not in entries:
                issues.append(
                    python_requirements.include_issue(
                        "INCLUDE_NOT_FOUND", path, include, "was not found in the repository."
                    )
                )
                continue
            is_constraint = include.kind == "constraint"
            if target in jobs:  # already known: parsed once, as itself
                jobs[target].constraint = jobs[target].constraint or is_constraint
                continue
            scope = job.scope or scope_from_name(posixpath.basename(path), "runtime")
            jobs[target] = Job(
                target, REQUIREMENTS, job.project, scope, job.constraint or is_constraint
            )
            new.append(target)
    return sorted(new)


def run_parser(job: Job, text: str) -> tuple[list[Evidence], list[Issue]]:
    """Call the parser that belongs to the job."""
    if job.parser == REQUIREMENTS:
        return python_requirements.parse(job.path, text, job.project, job.scope, job.constraint)
    return PARSERS[job.parser](job.path, text, job.project)
