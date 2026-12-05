"""Discovery (spec 5.4): go through the file list, find each project and the files it owns.

Discovery works from paths alone, except for the few files that say whether the repo uses Node
workspaces (package.json, pnpm-workspace.yaml, lerna.json). It runs in two steps so it can be
tested without a network:

1. workspace_files(tree, config) lists those files; the pipeline downloads them.
2. discover(tree, config, texts) does everything else and returns the projects, a Discovery
   summary (monorepo answer, counts, log) and any issues.
"""

import json
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any

import yaml

from analyzer.config import AnalysisConfig
from analyzer.errors import InvalidConfig, UnsupportedRepo
from analyzer.github_client import Tree, TreeEntry, too_large_issue
from analyzer.models import Discovery, Issue, LogEntry, NotAnalyzed, Project

PYTHON = "python"
NODE = "node"
ECOSYSTEM_LABELS = {PYTHON: "Python", NODE: "Node.js"}

PYTHON_MARKERS = frozenset({"pyproject.toml", "Pipfile", "setup.py", "setup.cfg"})
NODE_MARKER = "package.json"
REQUIREMENTS_FOLDER = "requirements"
LOCKFILES = {
    "Pipfile.lock": PYTHON,
    "poetry.lock": PYTHON,
    "uv.lock": PYTHON,
    "package-lock.json": NODE,
    "npm-shrinkwrap.json": NODE,
    "yarn.lock": NODE,
    "pnpm-lock.yaml": NODE,
}
PNPM_WORKSPACE = "pnpm-workspace.yaml"
LERNA = "lerna.json"
WORKSPACE_CONFIG_NAMES = frozenset({NODE_MARKER, PNPM_WORKSPACE, LERNA})
LERNA_DEFAULT_PACKAGES = ["packages/*"]

SOURCE_EXTENSIONS = {
    ".py": PYTHON,
    ".ipynb": PYTHON,
    ".js": NODE,
    ".jsx": NODE,
    ".ts": NODE,
    ".tsx": NODE,
    ".mjs": NODE,
    ".cjs": NODE,
}
TEST_FOLDERS = frozenset({"tests", "test", "__tests__", "spec"})

UNSUPPORTED_NAMES = {
    "environment.yml": "conda environment file",
    "environment.yaml": "conda environment file",
    "bun.lock": "Bun lockfile",
    "bun.lockb": "Bun lockfile (binary)",
    "pdm.lock": "PDM lockfile",
}
UNSUPPORTED_EXTENSIONS = {".vue": "Vue component", ".svelte": "Svelte component"}
NOT_SUPPORTED_YET = "format not supported yet"


# --- small path helpers -----------------------------------------------------------------------


def folder_of(path: str) -> str:
    """The folder a path is in, '.' for the repository root."""
    return PurePosixPath(path).parent.as_posix()


def file_name(path: str) -> str:
    """The last part of a path, e.g. 'requirements.txt'."""
    return PurePosixPath(path).name


def join(folder: str, name: str) -> str:
    """Join a folder ('.' = root) and a relative path the way GitHub writes paths."""
    return name if folder == "." else f"{folder}/{name}"


def is_inside(path: str, folder: str) -> bool:
    """True if path is folder itself or anywhere below it ('.' contains everything)."""
    return folder == "." or path == folder or path.startswith(folder + "/")


def relative_to(path: str, folder: str) -> str:
    """path written relative to folder (which must contain it); '.' for the folder itself."""
    if folder == "." or path == folder:
        return path if folder == "." else "."
    return path[len(folder) + 1 :]


def ancestors(folder: str) -> list[str]:
    """folder and every folder above it, deepest first, ending with '.'."""
    chain = [folder]
    while folder != ".":
        folder = folder_of(folder)
        chain.append(folder)
    return chain


def depth(path: str) -> int:
    """How many folders deep a path is ('a.py' → 0, 'src/a.py' → 1)."""
    return path.count("/")


def plural(count: int, word: str) -> str:
    """'1 project', '3 projects'."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


# --- recognising files ------------------------------------------------------------------------


def is_requirements_file(path: str) -> bool:
    """requirements*.txt-style files (incl. dev-requirements.txt) and any .txt in requirements/."""
    name = file_name(path).lower()
    if not name.endswith(".txt"):
        return False
    return "requirements" in name or file_name(folder_of(path)) == REQUIREMENTS_FOLDER


def manifest_folder(path: str) -> str:
    """The project folder a manifest belongs to: a requirements/ subfolder counts as its parent."""
    folder = folder_of(path)
    if file_name(folder) == REQUIREMENTS_FOLDER and file_name(path).endswith(".txt"):
        return folder_of(folder)
    return folder


def manifest_ecosystem(path: str) -> str | None:
    """'python' or 'node' if path is a project marker, else None."""
    name = file_name(path)
    if name == NODE_MARKER:
        return NODE
    if name in PYTHON_MARKERS or is_requirements_file(path):
        return PYTHON
    return None


def is_docker_file(path: str) -> bool:
    """Dockerfile, Dockerfile.*, *.dockerfile, docker-compose*.y(a)ml, compose*.y(a)ml."""
    name = file_name(path)
    lower = name.lower()
    if name == "Dockerfile" or name.startswith("Dockerfile.") or lower.endswith(".dockerfile"):
        return True
    is_yaml = lower.endswith((".yml", ".yaml"))
    return is_yaml and (lower.startswith("docker-compose") or lower.startswith("compose"))


def source_ecosystem(path: str) -> str | None:
    """'python' or 'node' for a source-code file, else None."""
    return SOURCE_EXTENSIONS.get(PurePosixPath(path).suffix.lower())


def is_test_file(path: str) -> bool:
    """Test folders (tests/, test/, __tests__/, spec/) and test file names (test_*.py, ...)."""
    folders = PurePosixPath(path).parts[:-1]
    if any(part in TEST_FOLDERS for part in folders):
        return True
    name = file_name(path)
    return (
        (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name == "conftest.py"
        or ".test." in name
        or ".spec." in name
    )


def unsupported_reason(path: str) -> str | None:
    """Why a recognised-but-unsupported file can't be read, or None if it isn't one."""
    name = file_name(path)
    kind = UNSUPPORTED_NAMES.get(name) or UNSUPPORTED_EXTENSIONS.get(
        PurePosixPath(name).suffix.lower()
    )
    return f"{kind}: {NOT_SUPPORTED_YET}" if kind else None


def ignored_folder(path: str, ignored_dirs: list[str]) -> str | None:
    """The top-most ignored folder that contains path (e.g. 'web/node_modules'), or None."""
    parts = PurePosixPath(path).parts[:-1]
    for index, part in enumerate(parts):
        if part in ignored_dirs:
            return "/".join(parts[: index + 1])
    return None


def wanted_ecosystems(config: AnalysisConfig) -> set[str]:
    """The ecosystems the ecosystem filter lets through."""
    return {PYTHON, NODE} if config.ecosystem == "auto" else {config.ecosystem}


def scope_root(config: AnalysisConfig) -> str:
    """The folder being analyzed: the subfolder option, or '.' for the whole repository."""
    return config.subfolder or "."


# --- step 1: which files discovery needs to read ----------------------------------------------


def workspace_files(tree: Tree, config: AnalysisConfig) -> list[TreeEntry]:
    """Files whose contents say whether Node workspaces are used (only when Node is wanted).

    Includes those in folders above the subfolder option, so a workspace member analyzed on
    its own still knows its workspace and shares the root lockfile.
    """
    if NODE not in wanted_ecosystems(config):
        return []
    root = scope_root(config)
    above = set(ancestors(root))
    return [
        entry
        for entry in tree.entries
        if entry.type == "blob"
        and file_name(entry.path) in WORKSPACE_CONFIG_NAMES
        and ignored_folder(entry.path, config.ignored_dirs) is None
        and (is_inside(entry.path, root) or folder_of(entry.path) in above)
    ]


# --- step 2: discovery ------------------------------------------------------------------------


@dataclass
class Workspace:
    """One Node workspace: its folder, its package globs and its (shared) lockfiles."""

    folder: str
    include: list[str]
    exclude: list[str]
    lockfiles: list[str] = field(default_factory=list)


@dataclass
class SourceCandidate:
    """A source file waiting for the source-file cap decision."""

    entry: TreeEntry
    project: Project
    is_test: bool


@dataclass
class State:
    """Everything discovery collects while it walks the file list."""

    config: AnalysisConfig
    projects: dict[tuple[str, str], Project] = field(default_factory=dict)
    log: list[LogEntry] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    not_analyzed: list[NotAnalyzed] = field(default_factory=list)
    repo_docker_files: list[str] = field(default_factory=list)
    shared_lockfiles: set[str] = field(default_factory=set)
    files_other: int = 0

    def use(self, path: str, reason: str) -> None:
        """Log a file that will be analyzed."""
        self.log.append(LogEntry(path=path, action="used", reason=reason))

    def skip(self, path: str, reason: str, files: int = 1) -> None:
        """Log a file (or a folder of files) that will not be analyzed."""
        self.log.append(LogEntry(path=path, action="skipped", reason=reason, files=files))

    def project(self, folder: str, ecosystem: str, has_manifest: bool = True) -> Project:
        """Get the project for (folder, ecosystem), creating it on first use."""
        key = (folder, ecosystem)
        if key not in self.projects:
            project_id = f"{ecosystem}:{folder}"
            self.projects[key] = Project(project_id, folder, ecosystem, has_manifest=has_manifest)
        return self.projects[key]

    def nearest_project(self, folder: str, ecosystem: str) -> Project | None:
        """The project of this ecosystem in folder or the closest folder above it."""
        for candidate in ancestors(folder):
            if (candidate, ecosystem) in self.projects:
                return self.projects[(candidate, ecosystem)]
        return None


def discover(
    tree: Tree, config: AnalysisConfig, texts: dict[str, str]
) -> tuple[list[Project], Discovery, list[Issue]]:
    """Find every project in the file list and the files that belong to it.

    texts holds the downloaded workspace files (see workspace_files). Raises InvalidConfig if
    the subfolder option names a folder that does not exist, and UnsupportedRepo if no Python
    or Node.js project is found.
    """
    state = State(config=config)
    blobs = sorted((entry for entry in tree.entries if entry.type == "blob"), key=lambda e: e.path)
    in_scope = select_in_scope(blobs, state)
    wanted = wanted_ecosystems(config)
    later: list[TreeEntry] = []  # lockfiles, sources and Docker files need the projects first
    for entry in in_scope:
        if not add_manifest(entry, wanted, state):
            later.append(entry)
    workspaces = find_workspaces(texts, {entry.path for entry in blobs}, state)
    candidates: list[SourceCandidate] = []
    docker_files: list[str] = []
    for entry in later:
        classify_other(entry, wanted, state, candidates, docker_files)
    apply_workspaces(workspaces, state)
    apply_source_cap(candidates, state)
    for path in docker_files:
        attach_docker_file(path, state)
    projects = sorted(state.projects.values(), key=lambda p: (p.path, p.ecosystem))
    if not projects:
        raise no_projects_error(config)
    for project in projects:
        for paths in (project.manifests, project.lockfiles, project.docker_files):
            paths.sort()
        project.source_files.sort()
        project.test_files.sort()
    return projects, summarize(blobs, projects, workspaces, candidates, state), state.issues


def select_in_scope(blobs: list[TreeEntry], state: State) -> list[TreeEntry]:
    """Drop files outside the subfolder option and inside ignored folders (logging both)."""
    config = state.config
    root = scope_root(config)
    if config.subfolder and not any(is_inside(entry.path, root) for entry in blobs):
        raise InvalidConfig(
            f"Subfolder '{config.subfolder}' does not exist in this repository.",
            hint="Check the folder name (it is case-sensitive), or leave 'subfolder' empty.",
        )
    ignored_counts: dict[str, int] = {}
    kept: list[TreeEntry] = []
    for entry in blobs:
        if not is_inside(entry.path, root):
            continue
        folder = ignored_folder(entry.path, config.ignored_dirs)
        if folder is None:
            kept.append(entry)
        else:
            ignored_counts[folder] = ignored_counts.get(folder, 0) + 1
    for folder, count in sorted(ignored_counts.items()):
        state.skip(f"{folder}/", "ignored folder", files=count)
    return kept


def add_manifest(entry: TreeEntry, wanted: set[str], state: State) -> bool:
    """If entry is a project marker, add it to its project and return True."""
    ecosystem = manifest_ecosystem(entry.path)
    if ecosystem is None:
        return False
    if ecosystem not in wanted:
        state.skip(entry.path, ecosystem_filter_reason(state.config))
        return True
    project = state.project(manifest_folder(entry.path), ecosystem)
    project.manifests.append(entry.path)
    state.use(entry.path, f"{ECOSYSTEM_LABELS[ecosystem]} manifest of {project.id}")
    return True


def classify_other(
    entry: TreeEntry,
    wanted: set[str],
    state: State,
    candidates: list[SourceCandidate],
    docker_files: list[str],
) -> None:
    """Handle a file that is not a manifest: lockfile, Docker file, source, unsupported, other."""
    path = entry.path
    name = file_name(path)
    if name in LOCKFILES:
        add_lockfile(path, LOCKFILES[name], wanted, state)
    elif name in (PNPM_WORKSPACE, LERNA):
        if not any(item.path == path for item in state.log):  # not read: see the issues
            state.skip(path, "workspace config that could not be read")
    elif is_docker_file(path):
        docker_files.append(path)
    elif (ecosystem := source_ecosystem(path)) is not None:
        add_source_candidate(entry, ecosystem, wanted, state, candidates)
    elif (reason := unsupported_reason(path)) is not None:
        state.not_analyzed.append(NotAnalyzed(path=path, reason=reason))
        state.skip(path, reason)
    else:
        state.files_other += 1


def add_lockfile(path: str, ecosystem: str, wanted: set[str], state: State) -> None:
    """Attach a lockfile to the project of its ecosystem in the same folder."""
    if ecosystem not in wanted:
        state.skip(path, ecosystem_filter_reason(state.config))
        return
    project = state.projects.get((folder_of(path), ecosystem))
    if project is None:
        if path not in state.shared_lockfiles:  # shared ones are logged by apply_workspaces
            state.skip(path, "lockfile with no manifest in the same folder")
        return
    project.lockfiles.append(path)
    state.use(path, f"lockfile of {project.id}")


def add_source_candidate(
    entry: TreeEntry,
    ecosystem: str,
    wanted: set[str],
    state: State,
    candidates: list[SourceCandidate],
) -> None:
    """Assign a source file to its nearest project (or the '(no manifest)' one) for the cap."""
    path = entry.path
    if not state.config.analyze_imports:
        state.skip(path, "source file (analyze_imports is off)")
        return
    if ecosystem not in wanted:
        state.skip(path, ecosystem_filter_reason(state.config))
        return
    is_test = is_test_file(path)
    if is_test and not state.config.include_tests:
        state.skip(path, "test file (include_tests is off)")
        return
    project = state.nearest_project(folder_of(path), ecosystem)
    if project is None:
        project = state.project(scope_root(state.config), ecosystem, has_manifest=False)
    project.source_files_total += 1
    max_bytes = state.config.max_file_bytes
    if entry.size is not None and entry.size > max_bytes:
        state.issues.append(too_large_issue(entry, max_bytes))
        state.skip(path, "source file over the size limit")
        return
    candidates.append(SourceCandidate(entry=entry, project=project, is_test=is_test))


def apply_source_cap(candidates: list[SourceCandidate], state: State) -> None:
    """Choose which source files get scanned: non-test first, shallower first, then A-Z."""
    limit = state.config.max_source_files
    candidates.sort(key=lambda c: (c.is_test, depth(c.entry.path), c.entry.path))
    for index, candidate in enumerate(candidates):
        path = candidate.entry.path
        if index >= limit:
            state.skip(path, f"source-file cap ({limit}) reached")
            continue
        candidate.project.source_files.append(path)
        tag = "test source file" if candidate.is_test else "source file"
        if candidate.is_test:
            candidate.project.test_files.append(path)
        state.use(path, f"{tag} of {candidate.project.id}")
    if len(candidates) > limit:
        state.issues.append(
            Issue(
                code="SOURCE_CAP_REACHED",
                severity="warning",
                file="",
                message=f"Only {limit} of {len(candidates)} source files will be scanned.",
                hint="Raise 'max_source_files' (up to 5000) or use the 'subfolder' option.",
            )
        )


def attach_docker_file(path: str, state: State) -> None:
    """Attach a Docker file to every project in the nearest folder that has one, else repo level."""
    folders_with_projects = {folder for folder, _ in state.projects}
    for folder in ancestors(folder_of(path)):
        if folder in folders_with_projects:
            owners = [p for (f, _), p in sorted(state.projects.items()) if f == folder]
            for project in owners:
                project.docker_files.append(path)
            state.use(path, "Docker file of " + ", ".join(p.id for p in owners))
            return
    state.repo_docker_files.append(path)
    state.use(path, "repository-level Docker file")


# --- Node workspaces --------------------------------------------------------------------------


def find_workspaces(texts: dict[str, str], all_paths: set[str], state: State) -> list[Workspace]:
    """Read every downloaded workspace config and return the workspaces they define."""
    workspaces: list[Workspace] = []
    for path in sorted(texts):
        name = file_name(path)
        if name not in WORKSPACE_CONFIG_NAMES:
            continue
        patterns = workspace_patterns(path, texts[path], state)
        if patterns is None:
            if name != NODE_MARKER:
                state.skip(path, "workspace config with no package list")
            continue
        folder = folder_of(path)
        existing = next((w for w in workspaces if w.folder == folder), None)
        if existing is None:
            existing = Workspace(folder=folder, include=[], exclude=[])
            existing.lockfiles = [
                join(folder, lock)
                for lock, ecosystem in sorted(LOCKFILES.items())
                if ecosystem == NODE and join(folder, lock) in all_paths
            ]
            workspaces.append(existing)
            state.shared_lockfiles.update(existing.lockfiles)
        for pattern in patterns:
            target = existing.exclude if pattern.startswith("!") else existing.include
            target.append(clean_glob(pattern.removeprefix("!")))
        if name != NODE_MARKER:
            state.use(path, f"workspace config of '{folder}'")
    return workspaces


def workspace_patterns(path: str, text: str, state: State) -> list[str] | None:
    """The package globs a workspace config lists, or None if the file defines no workspace."""
    name = file_name(path)
    try:
        data: Any = yaml.safe_load(text) if name == PNPM_WORKSPACE else json.loads(text)
    except (json.JSONDecodeError, yaml.YAMLError) as error:
        state.issues.append(unreadable_workspace_issue(path, error))
        return None
    if not isinstance(data, dict):
        return None
    if name == NODE_MARKER:
        value = data.get("workspaces")
        if isinstance(value, dict):
            value = value.get("packages")
    elif name == LERNA:
        value = data.get("packages", LERNA_DEFAULT_PACKAGES)
    else:
        value = data.get("packages")
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str) and item.strip()]


def clean_glob(pattern: str) -> str:
    """'./packages/*/' → 'packages/*'."""
    return pattern.strip().removeprefix("./").strip("/")


def glob_matches(pattern: str, path: str) -> bool:
    """Workspace glob match, part by part: '*' is one folder name, '**' any number of folders."""
    return parts_match(pattern.split("/"), path.split("/"))


def parts_match(pattern: list[str], path: list[str]) -> bool:
    """Recursive helper for glob_matches."""
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(parts_match(rest, path[index:]) for index in range(len(path) + 1))
    return bool(path) and fnmatchcase(path[0], head) and parts_match(rest, path[1:])


def is_member(folder: str, workspace: Workspace) -> bool:
    """True if a project folder matches the workspace's globs (and none of its '!' globs)."""
    if folder == workspace.folder or not is_inside(folder, workspace.folder):
        return False
    relative = relative_to(folder, workspace.folder)
    included = any(glob_matches(pattern, relative) for pattern in workspace.include)
    excluded = any(glob_matches(pattern, relative) for pattern in workspace.exclude)
    return included and not excluded


def apply_workspaces(workspaces: list[Workspace], state: State) -> None:
    """Mark Node projects that match a workspace's globs as members sharing its lockfiles.

    With nested workspaces the deepest matching one wins.
    """
    deepest_first = sorted(workspaces, key=lambda w: len(ancestors(w.folder)), reverse=True)
    for (folder, ecosystem), project in sorted(state.projects.items()):
        if ecosystem != NODE:
            continue
        workspace = next((w for w in deepest_first if is_member(folder, w)), None)
        if workspace is None:
            continue
        project.workspace_root = workspace.folder
        project.lockfiles = sorted(set(project.lockfiles) | set(workspace.lockfiles))
    used_paths = {entry.path for entry in state.log if entry.action == "used"}
    for workspace in workspaces:
        for lock in workspace.lockfiles:
            if lock not in used_paths:
                state.use(lock, f"shared lockfile of the workspace in '{workspace.folder}'")


# --- results and errors -----------------------------------------------------------------------


def summarize(
    blobs: list[TreeEntry],
    projects: list[Project],
    workspaces: list[Workspace],
    candidates: list[SourceCandidate],
    state: State,
) -> Discovery:
    """Build the Discovery summary: monorepo answer with its reason, counts and sorted log."""
    count = plural(len(projects), "project")
    if workspaces:
        monorepo, reason = True, f"Yes, {count} (workspaces)"
    elif len(projects) > 1:
        monorepo, reason = True, f"Yes, {count}"
    else:
        monorepo, reason = False, f"No, {count}"
    root = scope_root(state.config)
    logged = {entry.path for entry in state.log}  # e.g. a shared lockfile above the subfolder
    outside = [e for e in blobs if not is_inside(e.path, root) and e.path not in logged]
    if outside:
        state.skip("(outside subfolder)", f"outside the subfolder '{root}'", files=len(outside))
    log = sorted(state.log, key=lambda entry: (entry.path, entry.action))
    return Discovery(
        monorepo=monorepo,
        monorepo_reason=reason,
        repo_docker_files=sorted(state.repo_docker_files),
        not_analyzed=sorted(state.not_analyzed, key=lambda item: item.path),
        source_files_total=sum(project.source_files_total for project in projects),
        source_files_selected=sum(len(project.source_files) for project in projects),
        files_total=len(blobs),
        files_used=sum(entry.files for entry in log if entry.action == "used"),
        files_skipped=sum(entry.files for entry in log if entry.action == "skipped"),
        files_other=state.files_other,
        log=log,
    )


def ecosystem_filter_reason(config: AnalysisConfig) -> str:
    """Log reason for a file dropped by the ecosystem option."""
    return f"ecosystem filter ({ECOSYSTEM_LABELS[config.ecosystem]} only)"


def no_projects_error(config: AnalysisConfig) -> UnsupportedRepo:
    """UnsupportedRepo, with a hint that names the filters if they may be the reason."""
    filters = []
    if config.ecosystem != "auto":
        filters.append(f"ecosystem '{config.ecosystem}'")
    if config.subfolder:
        filters.append(f"subfolder '{config.subfolder}'")
    hint = None
    if filters:
        hint = f"The {' and '.join(filters)} option(s) may have excluded them. Try without."
    return UnsupportedRepo("No Python or Node.js project was found in this repository.", hint)


def unreadable_workspace_issue(path: str, error: Exception) -> Issue:
    """Issue for a workspace config that is not valid JSON/YAML."""
    first_line = str(error).splitlines()[0]
    return Issue(
        code="WORKSPACE_CONFIG_UNREADABLE",
        severity="warning",
        file=path,
        message=f"{path} could not be read ({first_line}), so its workspaces were not used.",
        hint="Fix the file's syntax; the rest of the analysis continues without it.",
    )
