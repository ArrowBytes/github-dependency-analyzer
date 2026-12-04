"""Download and parse every Python and Node dependency file discovery found.

requirements files can include others with '-r' (more requirements) and '-c' (constraints).
Rule (owner decision): every file is parsed exactly once, as itself. An include only makes sure
its target is downloaded and parsed too. A target that discovery did not already list (e.g.
'-r base.in') is parsed under the project and scope of the file that included it. Includes are
collected first and the files parsed afterwards, so a '-c' target is known to be a constraints
file before it is read. A 'seen' set stops include loops.

A Node lockfile shared by a workspace is downloaded once and parsed once per project that uses
it (Job.more_projects). package.json files that discovery already downloaded are not fetched
again. A manifest or lockfile that has no parser yet is listed as "found but not analyzed".
"""

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field

from analyzer.discovery import is_requirements_file
from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Evidence, Issue, NotAnalyzed, Project
from analyzer.parsers import (
    node_locks,
    node_package_json,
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
PACKAGE_JSON = "package-json"
NPM_LOCK = "npm-lock"
FILE_NAMES = {
    "Pipfile": PIPFILE,
    "Pipfile.lock": PIPFILE_LOCK,
    "pyproject.toml": PYPROJECT,
    "poetry.lock": POETRY_LOCK,
    "uv.lock": UV_LOCK,
    "setup.py": SETUP_PY,
    "setup.cfg": SETUP_CFG,
    "package.json": PACKAGE_JSON,
    "package-lock.json": NPM_LOCK,
    "npm-shrinkwrap.json": NPM_LOCK,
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
    PACKAGE_JSON: node_package_json.parse,
    NPM_LOCK: node_locks.parse_npm_lock,
}

Downloader = Callable[[list[TreeEntry]], Downloads]


@dataclass
class Job:
    """One file to parse: which parser, for which project(s), and how it was reached.

    more_projects: other projects that share the file (Node workspace members and the shared
    root lockfile); the file is parsed once for each of them too.
    """

    path: str
    parser: str
    project: Project
    scope: str | None = None  # None: take the scope hint from the file name
    constraint: bool = False
    more_projects: list[Project] = field(default_factory=list)

    @property
    def projects(self) -> list[Project]:
        """Every project this file is parsed for, first one first."""
        return [self.project, *self.more_projects]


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


def initial_jobs(projects: list[Project]) -> tuple[dict[str, Job], list[NotAnalyzed]]:
    """A job for every manifest and lockfile that has a parser; the others are not analyzed."""
    jobs: dict[str, Job] = {}
    not_analyzed: dict[str, NotAnalyzed] = {}
    for project in projects:
        for path in project.manifests + project.lockfiles:
            kind = parser_kind(path)
            if kind is None:
                reason = f"{posixpath.basename(path)} is not parsed yet"
                not_analyzed.setdefault(path, NotAnalyzed(path, reason))
            elif path not in jobs:
                jobs[path] = Job(path, kind, project)
            elif project.id not in {known.id for known in jobs[path].projects}:
                jobs[path].more_projects.append(project)
    return jobs, sorted(not_analyzed.values(), key=lambda item: item.path)


def parse_dependency_files(
    projects: list[Project],
    tree: Tree,
    download: Downloader,
    prefetched: dict[str, str | None] | None = None,
) -> ParsedFiles:
    """Download the projects' dependency files (following includes), then parse each once.

    prefetched: files already downloaded earlier (discovery's package.json files), path → text,
    or None when that download failed; these are not requested (or reported) again.
    """
    entries = {entry.path: entry for entry in tree.entries if entry.type == "blob"}
    jobs, not_analyzed = initial_jobs(projects)
    result = ParsedFiles(not_analyzed=not_analyzed)
    known = prefetched or {}
    texts: dict[str, str] = {
        path: text for path, text in known.items() if text is not None and path in jobs
    }
    pending = sorted(path for path in jobs if path not in known)
    while pending:
        downloads = download([entries[path] for path in pending])
        texts.update(downloads.texts)
        result.issues.extend(downloads.issues)
        result.missed.extend(downloads.missed)
        pending = follow_includes(pending, jobs, texts, entries, result.issues)
    for path in sorted(jobs):
        if path in texts:
            parse_job(jobs[path], texts[path], result)
    return result


def parse_job(job: Job, text: str, result: ParsedFiles) -> None:
    """Parse one downloaded file for each of its projects and collect what it gives."""
    for project in job.projects:
        evidence, issues = run_parser(job, text, project)
        result.evidence.extend(evidence)
        result.issues.extend(issues)
    if job.parser == PYPROJECT:
        result.not_analyzed.extend(python_pyproject.find_not_analyzed(job.path, text))
    if job.parser == PACKAGE_JSON:
        job.project.info = node_package_json.project_info(text)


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


def run_parser(job: Job, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Call the parser that belongs to the job, for one of its projects."""
    if job.parser == REQUIREMENTS:
        return python_requirements.parse(job.path, text, project, job.scope, job.constraint)
    return PARSERS[job.parser](job.path, text, project)
