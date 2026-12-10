"""Observations (spec 5.11): "worth a look" notes about how dependencies are managed.

These are dependency-management observations, not vulnerability findings. Each one has a
code, a severity (warning / info), a project, the dependency it is about (or none for a note
about the whole project), a message and links to its evidence.

| Code   | Fires when                                                     | Severity |
|--------|----------------------------------------------------------------|----------|
| OBS-01 | declared with no version constraint                            | warning* |
| OBS-02 | the project has a manifest but no lockfile                     | warning* |
| OBS-03 | manifest and lockfile inconsistent                             | warning  |
| OBS-04 | imported third-party package not declared                      | warning  |
| OBS-05 | declared but not observed in the inspected files (+ disclaimer) | info    |
| OBS-06 | mutable container tag ('latest' or no tag)                     | warning  |
| OBS-07 | git dependency on a branch or tag (or no ref), not a commit    | warning  |
| OBS-08 | local-path dependency                                          | info     |
| OBS-09 | the same package declared more than once                       | info     |
| OBS-10 | conflicting versions across manifest files                     | warning  |
| OBS-11 | more than one lockfile in one project                          | warning  |
| OBS-12 | package only loaded by a dynamic import                        | info     |
| OBS-13 | installed only by a Dockerfile RUN line, not in the manifest   | info     |

* OBS-01 is info when a lockfile or constraints file pins the version; OBS-02 is info when
  every declared package is pinned to one exact version.

OBS-03 covers three cases: a lockfile version that clashes with the manifest (conflicts.py),
a Node lockfile that records ranges for the package but not the one package.json asks for
now (stale), and a package missing from the lockfile that belongs to its manifest (Pipfile ↔
Pipfile.lock, Poetry ↔ poetry.lock, pyproject ↔ poetry.lock / uv.lock, package.json ↔ any
Node lockfile). requirements.txt has no lockfile of its own, so it is never checked this way.
Inside a Node workspace, the workspace's own packages are not checked (they are linked, not
locked), and a package that yarn
"resolutions" / npm "overrides" / "pnpm.overrides" force to a version is never "stale".

Owner decisions:
- one OBS-05 per dependency (the report can group them);
- duplicates (OBS-09) ignore a peer + dev pair, entries with different Python markers,
  Python optional extras and dependency groups (PEP 735 / Poetry groups: separate install
  sets that repeat packages on purpose), constraints files and Dockerfile RUN lines (OBS-13
  covers those);
- OBS-13 skips installer tools a Dockerfile upgrades (pip, setuptools, wheel, npm, yarn,
  pnpm, corepack);
- dependency observations are made only for the rows shown (include_dev / include_tests);
  project observations (OBS-02, OBS-11) always;
- OBS-02 skips projects that declare nothing and the repo-level infrastructure group.

Order (deterministic): project → severity (warnings first) → code → dependency → message.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from analyzer.conflicts import find_conflicts, place
from analyzer.models import Dependency, Evidence, Observation, ObservationLink, Project
from analyzer.normalize import normalize_name
from analyzer.parsers.npm_spec import exact_version
from analyzer.reconcile import (
    NOTE_NOT_PROOF,
    STATUS_DECLARED_NOT_OBSERVED,
    STATUS_OBSERVED_NOT_DECLARED,
    exact_pin,
    is_declaration,
    same_spacing,
)

WARNING, INFO = "warning", "info"
SEVERITY_ORDER = {WARNING: 0, INFO: 1}
DOCKER_SOURCES = frozenset({"dockerfile", "compose"})
DOCKERFILE = "dockerfile"
PNPM_LOCK = "pnpm-lock"
# declarations whose version can't be written as a constraint (other codes cover git / local)
NO_VERSION_TAGS = frozenset({"git", "local", "url", "env-var", "workspace", "catalog"})
# declarations a lockfile does not have to list
NOT_LOCKED_TAGS = frozenset({"peer", "local", "url", "env-var", "workspace"})
NOT_LOCKED_SCOPES = frozenset({"peer", "build"})
# which lockfiles belong to which manifest (Evidence.source_type values)
LOCK_PARTNERS = {
    "pipfile": frozenset({"pipfile-lock"}),
    "poetry": frozenset({"poetry-lock"}),
    "pyproject": frozenset({"poetry-lock", "uv-lock"}),
    "uv": frozenset({"uv-lock"}),
    "package-json": frozenset({"npm-lock", "yarn-lock", "pnpm-lock"}),
}

# installer tools a Dockerfile often upgrades ('pip install --upgrade pip'): not OBS-13
INSTALLERS = frozenset({"pip", "setuptools", "wheel", "npm", "yarn", "pnpm", "corepack"})

FileUrl = Callable[[str], str]


def build_observations(
    projects: list[Project],
    dependencies: list[Dependency],
    evidence: list[Evidence],
    file_url: FileUrl,
) -> list[Observation]:
    """All observations of one run, in their fixed order.

    dependencies: the rows shown (after include_dev / include_tests); evidence: every clue
    (used for the project-level checks and to know which lockfiles were read).
    """
    found: list[Observation] = []
    for project in projects:
        found += project_observations(project, evidence, file_url)
    facts = RepoFacts(
        lock_types=lockfile_types(evidence),
        own_packages=own_packages(projects),
        overrides=overrides_by_project(projects),
    )
    for dependency in dependencies:
        found += dependency_observations(dependency, facts)
    return sort_observations(found)


@dataclass
class RepoFacts:
    """What the OBS-03 lockfile checks need to know about the whole repository.

    lock_types: per project, the kinds of lockfile read ('yarn-lock'); own_packages: per
    Node workspace member, the names of the other packages of its workspace (the workspace
    links them from the repository, so no lockfile lists them); overrides: per Node project,
    the packages its package.json, or its workspace root's, forces to a version.
    """

    lock_types: dict[str, set[str]] = field(default_factory=dict)
    own_packages: dict[str, set[str]] = field(default_factory=dict)
    overrides: dict[str, set[str]] = field(default_factory=dict)


def own_packages(projects: list[Project]) -> dict[str, set[str]]:
    """Per Node project in a workspace: the names of its workspace's packages (the root and
    every member). A project outside any workspace gets none: it installs even a package of
    the same name from the registry."""
    by_workspace: dict[str, set[str]] = {}
    for project in projects:
        name = project.info.get("name")
        if project.ecosystem != "node" or not name:
            continue
        workspace = project.workspace_root if project.workspace_root is not None else project.path
        by_workspace.setdefault(workspace, set()).add(normalize_name(name, "node"))
    return {
        project.id: by_workspace.get(project.workspace_root, set())
        for project in projects
        if project.ecosystem == "node" and project.workspace_root is not None
    }


def overrides_by_project(projects: list[Project]) -> dict[str, set[str]]:
    """Per Node project: its own overrides plus its workspace root's (yarn reads resolutions
    only from the root package.json)."""
    roots = {p.path: p for p in projects if p.ecosystem == "node"}
    found: dict[str, set[str]] = {}
    for project in projects:
        names = set(project.overrides)
        root = roots.get(project.workspace_root or "")
        if root is not None:
            names |= set(root.overrides)
        if names:
            found[project.id] = names
    return found


def sort_observations(observations: list[Observation]) -> list[Observation]:
    """Project → severity (warnings first) → code → dependency → message."""
    return sorted(
        observations,
        key=lambda o: (
            o.project_id,
            SEVERITY_ORDER.get(o.severity, 9),
            o.code,
            o.dependency or "",
            o.message,
        ),
    )


# --- project observations (OBS-02, OBS-11) ----------------------------------------------------


def project_observations(
    project: Project, evidence: list[Evidence], file_url: FileUrl
) -> list[Observation]:
    """OBS-02 (no lockfile) and OBS-11 (several lockfiles) for one project."""
    if not project.has_manifest or project.ecosystem not in ("python", "node"):
        return []
    found: list[Observation] = []
    if len(project.lockfiles) > 1:
        found.append(
            Observation(
                "OBS-11",
                WARNING,
                project.id,
                None,
                f"{len(project.lockfiles)} lockfiles ({', '.join(project.lockfiles)}): "
                "different tools may install different versions; keeping one is safer.",
                [ObservationLink(path, None, file_url(path)) for path in project.lockfiles],
            )
        )
    if not project.lockfiles:
        found += no_lockfile(project, evidence, file_url)
    return found


def no_lockfile(project: Project, evidence: list[Evidence], file_url: FileUrl) -> list[Observation]:
    """OBS-02: a warning, or info when every declared package is pinned to one version
    (in its manifest or in a constraints file)."""
    mine = [
        item
        for item in evidence
        if item.project_id == project.id
        and item.kind == "declared"
        and item.source_type not in DOCKER_SOURCES
        and item.ecosystem in ("", project.ecosystem)
        and not {"workspace", "local"} & set(item.tags)
    ]
    declared = {key(item, project.ecosystem) for item in mine if is_declaration(item)}
    if not declared:
        return []
    pinned = {key(item, project.ecosystem) for item in mine if is_pinned(item, project.ecosystem)}
    links = [ObservationLink(path, None, file_url(path)) for path in project.manifests]
    count = f"{len(declared)} declared package(s)"
    if declared <= pinned:
        return [
            Observation(
                "OBS-02",
                INFO,
                project.id,
                None,
                f"No lockfile, but every declared package ({len(declared)}) is pinned to one "
                "exact version.",
                links,
            )
        ]
    return [
        Observation(
            "OBS-02",
            WARNING,
            project.id,
            None,
            f"No lockfile for {count}, so the versions installed can change from one "
            "install to the next.",
            links,
        )
    ]


def key(item: Evidence, ecosystem: str) -> str:
    """The normalized package name of a clue."""
    return normalize_name(item.raw_name, item.ecosystem or ecosystem)


def is_pinned(item: Evidence, ecosystem: str) -> bool:
    """True for one exact version ('==1.2.3', '1.2.3') or a git commit."""
    if "git-commit" in item.tags:
        return True
    exact = exact_version if (item.ecosystem or ecosystem) == "node" else exact_pin
    return exact(item.version_spec) is not None


def lockfile_types(evidence: list[Evidence]) -> dict[str, set[str]]:
    """Per project: the kinds of lockfile that were read and gave entries ('poetry-lock')."""
    types: dict[str, set[str]] = {}
    for item in evidence:
        if "lock-entry" in item.tags:
            types.setdefault(item.project_id, set()).add(item.source_type)
    return types


# --- dependency observations ------------------------------------------------------------------


def dependency_observations(
    dependency: Dependency, facts: RepoFacts | None = None
) -> list[Observation]:
    """Every observation about one dependency."""
    checks: list[Callable[[Dependency], list[Observation]]] = [
        no_version,
        lockfile_conflicts,
        undeclared,
        not_observed,
        mutable_image,
        git_branch,
        local_path,
        duplicates,
        dynamic_only,
        dockerfile_only,
    ]
    found = [observation for check in checks for observation in check(dependency)]
    return found + lockfile_gaps(dependency, facts or RepoFacts())


def new(
    dependency: Dependency, code: str, severity: str, message: str, items: list[Evidence]
) -> Observation:
    """An observation about one dependency, linking to the given evidence items."""
    links: dict[tuple[str, int], ObservationLink] = {}
    for item in sorted(items, key=place):
        links.setdefault((item.file_path, item.line), link(item))
    return Observation(
        code, severity, dependency.project_id, dependency.name, message, list(links.values())
    )


def link(item: Evidence) -> ObservationLink:
    """An evidence item as a link."""
    return ObservationLink(item.file_path, item.line, item.file_url)


def declarations(dependency: Dependency) -> list[Evidence]:
    """The real declarations of a dependency (no lockfile entries, no constraints)."""
    return [item for item in dependency.evidence if is_declaration(item)]


def no_version(dependency: Dependency) -> list[Observation]:
    """OBS-01: every declaration leaves the version open (no spec, '*', 'latest')."""
    if dependency.ecosystem == "docker":
        return []
    declared = declarations(dependency)
    plain = [item for item in declared if not NO_VERSION_TAGS & set(item.tags)]
    if not plain or any(item.version_spec for item in declared):
        return []
    if dependency.version_source == "workspace package":
        return []  # another package of this repository: its version is the repository's own
    if dependency.version_certainty == "exact":
        message = (
            f"'{dependency.name}' is declared without a version constraint; the "
            f"{dependency.version_source} pins {dependency.resolved_version}."
        )
        return [new(dependency, "OBS-01", INFO, message, plain)]
    message = (
        f"'{dependency.name}' is declared without a version constraint, so any version may be "
        "installed."
    )
    return [new(dependency, "OBS-01", WARNING, message, plain)]


def lockfile_conflicts(dependency: Dependency) -> list[Observation]:
    """OBS-03 (a lockfile is involved) and OBS-10 (only manifests) from the conflict check."""
    found: list[Observation] = []
    for conflict in find_conflicts(dependency.evidence, dependency.ecosystem):
        if conflict.with_lockfile:
            message = f"Manifest and lockfile disagree: {conflict.message}"
            found.append(new(dependency, "OBS-03", WARNING, message, conflict.items))
        else:
            message = f"Conflicting versions across files: {conflict.message}"
            found.append(new(dependency, "OBS-10", WARNING, message, conflict.items))
    return found


def lockfile_gaps(dependency: Dependency, facts: RepoFacts) -> list[Observation]:
    """OBS-03: a declared package the project's lockfile does not list (missing), or, for
    Node, lists only for other ranges than package.json asks for now (stale).

    Not for the repository's own packages (a workspace links them, no lockfile lists them),
    and not 'stale' for a package an override forces to a version."""
    if dependency.ecosystem == "docker":
        return []
    if dependency.name in facts.own_packages.get(dependency.project_id, set()):
        return []
    lock_types = facts.lock_types.get(dependency.project_id, set())
    overridden = dependency.name in facts.overrides.get(dependency.project_id, set())
    locks = [item for item in dependency.evidence if "lock-entry" in item.tags]
    clashing = [
        id(item)
        for conflict in find_conflicts(dependency.evidence, dependency.ecosystem)
        if conflict.with_lockfile
        for item in conflict.items
    ]  # lockfile_conflicts already reports these declarations (OBS-03)
    messages: dict[str, list[Evidence]] = {}
    for item in declarations(dependency):
        if item.scope in NOT_LOCKED_SCOPES or NOT_LOCKED_TAGS & set(item.tags):
            continue
        if id(item) in clashing:
            continue
        partners = LOCK_PARTNERS.get(item.source_type, frozenset()) & lock_types
        if not partners:
            continue
        mine = [lock for lock in locks if lock.source_type in partners]
        problem = lock_problem(dependency, item, mine, overridden)
        if problem:
            messages.setdefault(problem, []).append(item)
    return [new(dependency, "OBS-03", WARNING, text, items) for text, items in messages.items()]


def lock_problem(
    dependency: Dependency, item: Evidence, locks: list[Evidence], overridden: bool = False
) -> str:
    """'' when the lockfile(s) list what item declares, else the sentence saying what's wrong."""
    where = f"{item.file_path} line {item.line}"
    if dependency.ecosystem != "node":
        if locks:
            return ""
        return f"'{dependency.name}' is declared in {where} but missing from the lockfile."
    ranged = [lock for lock in locks if lock.requested]
    asked = same_spacing(item.requested)
    if any(same_spacing(lock.requested) == asked for lock in ranged):
        return ""
    files_with_ranges = {lock.file_path for lock in ranged}
    if any(
        not lock.requested
        and lock.source_type != PNPM_LOCK
        and lock.file_path not in files_with_ranges
        for lock in locks
    ):
        return ""  # a lockfile that records no ranges (npm v1) lists it
    if ranged and overridden:
        return ""  # the lockfile records the version the override forces
    if ranged:
        recorded = ", ".join(sorted({f"'{lock.requested}'" for lock in ranged}))
        files = ", ".join(sorted(files_with_ranges))
        verb = "records" if len(files_with_ranges) == 1 else "record"
        return (
            f"{files} {verb} '{dependency.name}' only for {recorded}, but {where} asks for "
            f"'{item.requested}'; the lockfile looks out of date."
        )
    return f"'{dependency.name}' is declared in {where} but missing from the lockfile."


def undeclared(dependency: Dependency) -> list[Observation]:
    """OBS-04: imported but not declared."""
    if dependency.status != STATUS_OBSERVED_NOT_DECLARED:
        return []
    message = f"'{dependency.name}' is imported but not declared in this project's manifest."
    if dependency.category == "unknown":
        message += " Its package name is only assumed from the import name."
    imports = [item for item in dependency.evidence if item.kind == "observed"]
    return [new(dependency, "OBS-04", WARNING, message, imports)]


def not_observed(dependency: Dependency) -> list[Observation]:
    """OBS-05: declared, but no import found in the scanned files (with the disclaimer)."""
    if dependency.status != STATUS_DECLARED_NOT_OBSERVED:
        return []
    message = (
        f"'{dependency.name}' is declared but no use of it was found in the inspected files. "
        + NOTE_NOT_PROOF
    )
    return [new(dependency, "OBS-05", INFO, message, declarations(dependency))]


def mutable_image(dependency: Dependency) -> list[Observation]:
    """OBS-06: an image named with 'latest' or no tag."""
    moving = [
        item for item in dependency.evidence if {"image-latest", "image-untagged"} & set(item.tags)
    ]
    if not moving:
        return []
    message = (
        f"Image '{dependency.name}' uses 'latest' or no tag, which can point to a different "
        "image at any time; a fixed tag or a digest keeps builds repeatable."
    )
    return [new(dependency, "OBS-06", WARNING, message, moving)]


def git_branch(dependency: Dependency) -> list[Observation]:
    """OBS-07: a git dependency on a branch or tag, or without a ref."""
    moving = [
        item
        for item in declarations(dependency)
        if "git" in item.tags and "git-commit" not in item.tags
    ]
    if not moving:
        return []
    refs = sorted({item.ref for item in moving if item.ref})
    on = f"'{', '.join(refs)}'" if refs else "no ref (the default branch)"
    message = (
        f"Git dependency '{dependency.name}' points to {on} instead of a commit, so its code "
        "can change without any file in this repository changing."
    )
    return [new(dependency, "OBS-07", WARNING, message, moving)]


def local_path(dependency: Dependency) -> list[Observation]:
    """OBS-08: installed from a local path."""
    local = [item for item in declarations(dependency) if "local" in item.tags]
    if not local:
        return []
    paths = ", ".join(sorted({item.location for item in local if item.location})) or "a local path"
    message = (
        f"'{dependency.name}' is installed from {paths}, so it can't be installed or checked "
        "independently of this repository."
    )
    return [new(dependency, "OBS-08", INFO, message, local)]


def duplicates(dependency: Dependency) -> list[Observation]:
    """OBS-09: declared more than once in the project (see the module docstring for what
    does not count)."""
    if dependency.ecosystem == "docker":
        return []
    entries = [item for item in declarations(dependency) if item.source_type not in DOCKER_SOURCES]
    if dependency.ecosystem == "python":
        entries = [
            item for item in entries if item.scope != "optional" and "group" not in item.tags
        ]
    else:
        peers = [item for item in entries if item.scope == "peer" or "peer" in item.tags]
        others = [item for item in entries if item not in peers]
        if peers and others and all(item.scope == "dev" for item in others):
            entries = others  # a peer dependency + its dev copy is the usual pattern
    groups: dict[str, list[Evidence]] = {}
    for item in sorted(entries, key=place):
        groups.setdefault(item.marker, []).append(item)
    found: list[Observation] = []
    for group in groups.values():
        places = list(dict.fromkeys(f"{item.file_path} line {item.line}" for item in group))
        if len(places) > 1:
            message = f"'{dependency.name}' is declared {len(places)} times: {', '.join(places)}."
            found.append(new(dependency, "OBS-09", INFO, message, group))
    return found


def dynamic_only(dependency: Dependency) -> list[Observation]:
    """OBS-12: only loaded by a dynamic import (no static import, no script use)."""
    imports = [item for item in dependency.evidence if item.kind == "observed"]
    if not imports or any("dynamic" not in item.tags for item in imports):
        return []
    if any(item.kind == "referenced" for item in dependency.evidence):
        return []
    message = (
        f"'{dependency.name}' is only loaded by a dynamic import (importlib / __import__ / "
        "import()), so its use can't be confirmed by reading the code."
    )
    return [new(dependency, "OBS-12", INFO, message, imports)]


def dockerfile_only(dependency: Dependency) -> list[Observation]:
    """OBS-13: a Python / Node package installed only by a Dockerfile RUN line."""
    if dependency.ecosystem == "docker" or dependency.name in INSTALLERS:
        return []
    declared = declarations(dependency)
    if not declared or any(item.source_type != DOCKERFILE for item in declared):
        return []
    message = (
        f"'{dependency.name}' is installed only by a Dockerfile RUN line, not listed in the "
        "project's manifest, so tools that read the manifest won't see it."
    )
    return [new(dependency, "OBS-13", INFO, message, declared)]
