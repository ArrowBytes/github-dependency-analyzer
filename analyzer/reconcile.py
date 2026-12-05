"""Groups evidence into one Dependency per package and decides status and version certainty.

Still basic (the full decision table of spec 5.10 arrives in M9):
- only names a project declares directly become dependencies; names seen only in lockfiles or
  constraints files are dependencies of dependencies and are just counted (transitive_counts);
- names are compared per ecosystem: Python names by PEP 503, npm names in lowercase, images
  without Docker Hub's 'docker.io/' and 'library/';
- a declared package is 'Declared and observed' (status rule 2) when an import has exactly its
  normalized name (M7, owner decision; import-name mapping such as yaml → pyyaml arrives in M8)
  or when a package.json script runs its command (M5a); a package seen only through a dynamic
  import stays 'Unable to determine' (rule 5); a container image is 'Declared (infrastructure)'
  (M6); every other status is 'Unable to determine' until M9. Imported names that match no
  declaration are not dependencies yet (rule 4 needs M8's filters) and are only counted.
"""

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.models import Dependency, Evidence
from analyzer.normalize import normalize_name
from analyzer.parsers.npm_spec import exact_version

STATUS_UNABLE = "Unable to determine"
STATUS_DECLARED_OBSERVED = "Declared and observed"
STATUS_INFRASTRUCTURE = "Declared (infrastructure)"
DECLARING_KINDS = frozenset({"declared", "infrastructure"})
NOTE_NO_IMPORTS = (
    "Source-code imports were not analyzed for this project, so it is unknown whether this "
    "dependency is used."
)
NOTE_NOT_FOUND = {
    "python": "No import with this exact name was found in the scanned source files; import "
    "names that differ from the package name (e.g. 'yaml' for pyyaml) are not matched yet.",
    "node": "No import or require() of this package was found in the scanned source files.",
}
NOTE_DYNAMIC_ONLY = (
    "Only loaded by a dynamic import (importlib / __import__), which does not show that the "
    "code really uses it."
)
UNKNOWN_VERSION_TAGS = frozenset({"env-var", "local", "url", "catalog"})


def is_declaration(item: Evidence) -> bool:
    """True for a real declaration or image (not a lockfile entry, not a '-c' constraint)."""
    return item.kind in DECLARING_KINDS and "constraint" not in item.tags


GroupKey = tuple[str, str, str]  # (project id, ecosystem, normalized name)


def ecosystem_of(item: Evidence) -> str:
    """The clue's ecosystem: its own ('docker' for images), else its project's ('node:web')."""
    if item.ecosystem:
        return item.ecosystem
    prefix = item.project_id.split(":", 1)[0]
    return "docker" if prefix == "infrastructure" else prefix


def group_evidence(evidence: list[Evidence]) -> dict[GroupKey, list[Evidence]]:
    """Group evidence by the spec's merge key (project, ecosystem, normalized name), keeping
    file order inside each group."""
    groups: dict[GroupKey, list[Evidence]] = {}
    for item in evidence:
        ecosystem = ecosystem_of(item)
        key = (item.project_id, ecosystem, normalize_name(item.raw_name, ecosystem))
        groups.setdefault(key, []).append(item)
    return groups


def reconcile(
    evidence: list[Evidence], scanned_projects: set[str] | frozenset[str] = frozenset()
) -> list[Dependency]:
    """One Dependency per directly declared package; sorted by project, then name.

    scanned_projects: ids of the projects whose source files were scanned for imports.
    """
    dependencies = [
        build_dependency(key, items, scanned_projects)
        for key, items in group_evidence(evidence).items()
        if any(is_declaration(item) for item in items)
    ]
    return sorted(dependencies, key=lambda d: (d.project_id, d.name, d.ecosystem))


def transitive_counts(evidence: list[Evidence]) -> dict[str, int]:
    """Per project: how many names appear only in lockfiles/constraints (not declared directly).

    Links to the repo's own workspace packages are not dependencies of dependencies, so they
    are not counted; neither are names that were only imported.
    """
    counts: dict[str, int] = {}
    for (project_id, _, _), items in group_evidence(evidence).items():
        if all("workspace" in item.tags or item.kind == "observed" for item in items):
            continue
        if not any(is_declaration(item) for item in items):
            counts[project_id] = counts.get(project_id, 0) + 1
    return counts


def unmatched_imports(evidence: list[Evidence]) -> int:
    """How many imported names (per project and ecosystem) match no declared package.

    Node's own modules ('fs', tag "builtin") are not counted.
    """
    return sum(
        1
        for items in group_evidence(evidence).values()
        if any(item.kind == "observed" and "builtin" not in item.tags for item in items)
        and not any(is_declaration(item) for item in items)
    )


def build_dependency(
    key: GroupKey, items: list[Evidence], scanned_projects: set[str] | frozenset[str] = frozenset()
) -> Dependency:
    """Turn all the evidence for one package (or image) in one project into a Dependency."""
    project_id, ecosystem, name = key
    declarations = [item for item in items if is_declaration(item)]
    scripts = sorted({item.location for item in items if item.kind == "referenced"})
    imports = [item for item in items if item.kind == "observed"]
    static_imports = [item for item in imports if "dynamic" not in item.tags]
    certainty, source, resolved = version_certainty(items, ecosystem)
    notes = [f"Run by package.json script(s): {', '.join(scripts)}."] if scripts else []
    if ecosystem == "docker":
        status = STATUS_INFRASTRUCTURE
    elif scripts or static_imports:
        status = STATUS_DECLARED_OBSERVED
    elif imports:
        status, notes = STATUS_UNABLE, [NOTE_DYNAMIC_ONLY]
    else:
        scanned = project_id in scanned_projects and project_id.startswith(f"{ecosystem}:")
        status, notes = STATUS_UNABLE, [NOTE_NOT_FOUND[ecosystem] if scanned else NOTE_NO_IMPORTS]
    return Dependency(
        name=name,
        ecosystem=ecosystem,
        project_id=project_id,
        scopes=sorted({item.scope for item in declarations}),
        status=status,
        observed=bool(scripts or imports),
        version_certainty=certainty,
        version_source=source,
        resolved_version=resolved,
        declared_specs=sorted({item.version_spec for item in declarations if item.version_spec}),
        evidence=items,
        notes=notes,
    )


def version_certainty(
    items: list[Evidence], ecosystem: str = "python"
) -> tuple[str, str, str | None]:
    """Return (certainty, version source, exact version or None); the first rule that fits wins.

    exact: lockfile pin > git commit > pin in a manifest > pin in a constraints file;
    unknown (workspace package): another package of this repo, whatever range is asked for;
    constrained: any version range; unbounded: a git branch, or no version at all;
    unknown: only versions we cannot know (environment variable, local path, plain URL,
    pnpm catalog).
    """
    if ecosystem == "docker":
        return image_certainty(items)
    exact = exact_version if ecosystem == "node" else exact_pin  # '1.2.3' vs '==1.2.3'
    declarations = [item for item in items if is_declaration(item)]
    constraints = [item for item in items if "constraint" in item.tags]
    locks = [item for item in items if "lock-entry" in item.tags]
    if ecosystem == "node":
        locks = matching_locks(locks, declarations)
    for item in locks:
        version = exact(item.version_spec)
        if version is not None:
            return "exact", "lockfile", version
    for item in declarations:
        if "git-commit" in item.tags:
            return "exact", "git commit", item.ref
    for group, label in ((declarations, "pinned in manifest"), (constraints, "constraints file")):
        for item in group:
            version = exact(item.version_spec)
            if version is not None:
                return "exact", label, version
    if any("workspace" in item.tags for item in items):
        return "unknown", "workspace package", None
    if any(item.version_spec for item in declarations):
        return "constrained", "range in manifest", None
    if any(item.version_spec for item in constraints):
        return "constrained", "range in constraints file", None
    if any("git-branch" in item.tags for item in declarations):
        return "unbounded", "git branch", None
    if declarations and all(UNKNOWN_VERSION_TAGS & set(item.tags) for item in declarations):
        return "unknown", "unable to determine", None
    return "unbounded", "none", None


def image_certainty(items: list[Evidence]) -> tuple[str, str, str | None]:
    """Container images: a digest is exact; a tag can be moved (constrained); 'latest' or no
    tag is unbounded; a tag hidden in a variable is unknown. The first rule that fits wins."""
    for tag, certainty, source in (
        ("image-digest", "exact", "image digest"),
        ("image-tag", "constrained", "image tag"),
        ("image-latest", "unbounded", "latest tag"),
        ("image-untagged", "unbounded", "no tag"),
    ):
        for item in items:
            if tag in item.tags:
                return certainty, source, item.ref if certainty == "exact" else None
    return "unknown", "unable to determine", None


def matching_locks(locks: list[Evidence], declarations: list[Evidence]) -> list[Evidence]:
    """The Node lockfile entries that really belong to what package.json asked for.

    yarn and pnpm lockfiles can hold several versions of one name ('lodash@^3' → 3.10.1 and
    'lodash@^4' → 4.17.21), so an entry counts only if the range it records ('requested')
    is the range package.json wrote. A lockfile that records ranges for this name but not
    package.json's range is out of date for it (OBS-03, M10) and gives no version. Entries
    from files that record no range (npm v1, other packages' copies) are used only when
    they all agree on one version.
    """
    asked = {same_spacing(item.requested) for item in declarations if item.requested}
    matched = [item for item in locks if item.requested and same_spacing(item.requested) in asked]
    if matched:
        return matched
    files_with_ranges = {item.file_path for item in locks if item.requested}
    others = [
        item for item in locks if not item.requested and item.file_path not in files_with_ranges
    ]
    return others if len({item.version_spec for item in others}) == 1 else []


def same_spacing(text: str) -> str:
    """'>= 1.0   <2' and '>= 1.0 <2' compare equal: runs of spaces become one."""
    return " ".join(text.split())


def exact_pin(spec: str) -> str | None:
    """Return the version if spec is one exact pin like '==1.2.3' (not '==1.*'), else None."""
    try:
        specifiers = list(SpecifierSet(spec))
    except InvalidSpecifier:
        return None
    if len(specifiers) != 1:
        return None
    only = specifiers[0]
    if only.operator in ("==", "===") and "*" not in only.version:
        return only.version
    return None
