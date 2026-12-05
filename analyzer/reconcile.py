"""Groups evidence into one Dependency per package and decides status and version certainty.

Still basic (the full decision table of spec 5.10 arrives in M9):
- evidence is grouped per project, ecosystem and normalized name: Python names by PEP 503, npm
  names in lowercase, images without Docker Hub's 'docker.io/' and 'library/'; an import is
  grouped under the package it was matched to (Evidence.package, set by mapping.py: 'yaml'
  → pyyaml);
- a name the project declares becomes a dependency. It is 'Declared and observed' (status rule
  2) when an import of it was found, when a package.json script runs its command (M5a), or,
  for type definitions (@types/x, types-x, x-stubs), when 'x' is imported; a package seen only
  through a dynamic import stays 'Unable to determine' (rule 5); a container image is
  'Declared (infrastructure)' (M6);
- a name that is imported but not declared is 'Observed but not declared' (rule 4), with
  scope 'test' if it is only imported by test files, else 'runtime (inferred)'; when only a
  dynamic import loads it, it is 'Unable to determine'. Imports of Python's standard library,
  of Node's own modules and of the repository's other packages give no row of their own;
- names seen only in lockfiles or constraints files are dependencies of dependencies and are
  just counted (transitive_counts);
- every other status is 'Unable to determine' until M9.
"""

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.mapping import (
    IMPORT_MAP,
    NAMESPACE,
    SWAP,
    UNMAPPED,
    map_key,
    module_of,
    namespace_parts,
)
from analyzer.models import Dependency, Evidence
from analyzer.normalize import normalize_name
from analyzer.parsers.npm_spec import exact_version

STATUS_UNABLE = "Unable to determine"
STATUS_DECLARED_OBSERVED = "Declared and observed"
STATUS_OBSERVED_NOT_DECLARED = "Observed but not declared"
STATUS_INFRASTRUCTURE = "Declared (infrastructure)"
DECLARING_KINDS = frozenset({"declared", "infrastructure"})
# imports that give no row of their own: the standard library, Node's own modules, and other
# packages of this repository
SET_ASIDE_TAGS = frozenset({"stdlib", "builtin", "workspace"})
SCOPE_INFERRED = "runtime (inferred)"
NOTE_NO_IMPORTS = (
    "Source-code imports were not analyzed for this project, so it is unknown whether this "
    "dependency is used."
)
NOTE_NOT_FOUND = {
    "python": "No import of this package was found in the scanned source files (import names "
    "that differ from the package name are matched through data/import_map.yaml; a package "
    "missing from that list may be missed).",
    "node": "No import or require() of this package was found in the scanned source files.",
}
NOTE_DYNAMIC_ONLY = (
    "Only loaded by a dynamic import (importlib / __import__ / import()), which does not show "
    "that the code really uses it."
)
NOTE_MAPPING_UNCERTAIN = (
    "Mapping uncertain: no declared package has this import name and data/import_map.yaml "
    "does not list it, so the package name is assumed to be the import name."
)
NOTE_FROM_LOCKFILE = (
    "Not declared directly, but a lockfile lists it (installed as a dependency of another "
    "package); its version comes from there."
)
UNKNOWN_VERSION_TAGS = frozenset({"env-var", "local", "url", "catalog"})


def is_declaration(item: Evidence) -> bool:
    """True for a real declaration or image (not a lockfile entry, not a '-c' constraint)."""
    return item.kind in DECLARING_KINDS and "constraint" not in item.tags


def counts_as_import(item: Evidence) -> bool:
    """True for an import that can make a row of its own (not stdlib, not a Node module, not
    another package of this repository)."""
    return item.kind == "observed" and not SET_ASIDE_TAGS & set(item.tags)


def gets_row(items: list[Evidence]) -> bool:
    """A group becomes a dependency if it is declared or imported (rules 2-5)."""
    return any(is_declaration(item) or counts_as_import(item) for item in items)


GroupKey = tuple[str, str, str]  # (project id, ecosystem, normalized name)
ImportIndex = dict[tuple[str, str], set[str]]  # (project id, ecosystem) → imported packages


def ecosystem_of(item: Evidence) -> str:
    """The clue's ecosystem: its own ('docker' for images), else its project's ('node:web')."""
    if item.ecosystem:
        return item.ecosystem
    prefix = item.project_id.split(":", 1)[0]
    return "docker" if prefix == "infrastructure" else prefix


def group_evidence(evidence: list[Evidence]) -> dict[GroupKey, list[Evidence]]:
    """Group evidence by the spec's merge key (project, ecosystem, normalized name), keeping
    file order inside each group. Imports use the package they were matched to."""
    groups: dict[GroupKey, list[Evidence]] = {}
    for item in evidence:
        ecosystem = ecosystem_of(item)
        name = item.package or normalize_name(item.raw_name, ecosystem)
        groups.setdefault((item.project_id, ecosystem, name), []).append(item)
    return groups


def reconcile(
    evidence: list[Evidence], scanned_projects: set[str] | frozenset[str] = frozenset()
) -> list[Dependency]:
    """One Dependency per declared or imported package; sorted by project, then name.

    scanned_projects: ids of the projects whose source files were scanned for imports.
    """
    groups = group_evidence(evidence)
    imported = import_index(groups)
    dependencies = [
        build_dependency(key, items, scanned_projects, imported)
        for key, items in groups.items()
        if gets_row(items)
    ]
    return sorted(dependencies, key=lambda d: (d.project_id, d.name, d.ecosystem))


def import_index(groups: dict[GroupKey, list[Evidence]]) -> ImportIndex:
    """Per project and ecosystem, the packages imported statically (not only dynamically);
    'node' is added when a Node module is imported (it is what @types/node describes)."""
    index: ImportIndex = {}
    for (project_id, ecosystem, name), items in groups.items():
        static = [i for i in items if i.kind == "observed" and "dynamic" not in i.tags]
        if static:
            names = index.setdefault((project_id, ecosystem), set())
            names.add(name)
            if any("builtin" in item.tags for item in static):
                names.add("node")
    return index


def stub_base(name: str, ecosystem: str) -> str | None:
    """The package a type-definition package describes: '@types/react' → react,
    '@types/babel__core' → @babel/core, 'types-requests' and 'requests-stubs' → requests."""
    if ecosystem == "node" and name.startswith("@types/"):
        base = name.removeprefix("@types/")
        return "@" + base.replace("__", "/", 1) if "__" in base else base
    if ecosystem == "python" and name.startswith("types-"):
        return name.removeprefix("types-")
    if ecosystem == "python" and name.endswith("-stubs"):
        return name.removesuffix("-stubs")
    return None


def transitive_counts(evidence: list[Evidence]) -> dict[str, int]:
    """Per project: how many names appear only in lockfiles/constraints (not declared directly).

    Links to the repo's own workspace packages are not dependencies of dependencies, so they
    are not counted; neither are names that were only imported, nor lockfile names the code
    imports (those are 'Observed but not declared' rows).
    """
    counts: dict[str, int] = {}
    for (project_id, _, _), items in group_evidence(evidence).items():
        if gets_row(items):
            continue
        if all("workspace" in item.tags or item.kind == "observed" for item in items):
            continue
        counts[project_id] = counts.get(project_id, 0) + 1
    return counts


def uncertain_mappings(evidence: list[Evidence]) -> int:
    """How many undeclared imported names (per project and ecosystem) were matched to no
    package by any rule, so their package name is only assumed ('mapping uncertain')."""
    return sum(
        1
        for items in group_evidence(evidence).values()
        if not any(is_declaration(item) for item in items)
        and any(counts_as_import(item) and is_uncertain(item) for item in items)
    )


def is_uncertain(item: Evidence) -> bool:
    """An import no rule matched (also one never sent through mapping.py)."""
    return item.mapping in (UNMAPPED, "")


def build_dependency(
    key: GroupKey,
    items: list[Evidence],
    scanned_projects: set[str] | frozenset[str] = frozenset(),
    imported: ImportIndex | None = None,
) -> Dependency:
    """Turn all the evidence for one package (or image) in one project into a Dependency."""
    project_id, ecosystem, name = key
    declarations = [item for item in items if is_declaration(item)]
    scripts = sorted({item.location for item in items if item.kind == "referenced"})
    imports = [item for item in items if item.kind == "observed"]
    static_imports = [item for item in imports if "dynamic" not in item.tags]
    base = stub_base(name, ecosystem)
    typed = base is not None and base in (imported or {}).get((project_id, ecosystem), set())
    certainty, source, resolved = version_certainty(items, ecosystem)
    notes = [f"Run by package.json script(s): {', '.join(scripts)}."] if scripts else []
    notes += mapping_notes(imports)
    scopes = sorted({item.scope for item in declarations})
    if not declarations:
        status = STATUS_OBSERVED_NOT_DECLARED if static_imports else STATUS_UNABLE
        notes += [] if static_imports else [NOTE_DYNAMIC_ONLY]
        notes += [NOTE_MAPPING_UNCERTAIN] if any(map(is_uncertain, imports)) else []
        notes += [NOTE_FROM_LOCKFILE] if any("lock-entry" in i.tags for i in items) else []
        scopes = ["test" if all(item.scope == "test" for item in imports) else SCOPE_INFERRED]
    elif ecosystem == "docker":
        status = STATUS_INFRASTRUCTURE
    elif scripts or static_imports:
        status = STATUS_DECLARED_OBSERVED
    elif typed:
        status = STATUS_DECLARED_OBSERVED
        notes.append(f"Type definitions for '{base}', which is imported, so they count as used.")
    elif imports:
        status, notes = STATUS_UNABLE, [*notes, NOTE_DYNAMIC_ONLY]
    else:
        scanned = project_id in scanned_projects and project_id.startswith(f"{ecosystem}:")
        status, notes = STATUS_UNABLE, [NOTE_NOT_FOUND[ecosystem] if scanned else NOTE_NO_IMPORTS]
    return Dependency(
        name=name,
        ecosystem=ecosystem,
        project_id=project_id,
        scopes=scopes,
        status=status,
        observed=bool(scripts or imports or typed),
        version_certainty=certainty,
        version_source=source,
        resolved_version=resolved,
        declared_specs=sorted({item.version_spec for item in declarations if item.version_spec}),
        evidence=items,
        notes=notes,
    )


def mapping_notes(imports: list[Evidence]) -> list[str]:
    """Say under which names a package was imported when that differs from its own name."""
    shown = {SWAP: "'_'/'-' swapped", IMPORT_MAP: "data/import_map.yaml", NAMESPACE: "namespace"}
    names: dict[str, set[str]] = {}
    for item in imports:
        if item.mapping in shown:
            names.setdefault(shown[item.mapping], set()).add(import_name(item))
    return [
        f"Imported as {', '.join(repr(n) for n in sorted(found))} (matched by {how})."
        for how, found in names.items()
    ]


def import_name(item: Evidence) -> str:
    """The import name that was matched: 'google.cloud.storage' for a namespace package (not
    'google.cloud.storage.blob'), the import map's key ('google.protobuf', 'yaml'), else the
    top-level name."""
    ecosystem = ecosystem_of(item)
    module = module_of(item, ecosystem)
    if item.mapping == NAMESPACE:
        return ".".join(module.split(".")[: namespace_parts(module) or 1])
    if item.mapping == IMPORT_MAP:
        return map_key(module, ecosystem) or item.raw_name
    return item.raw_name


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
