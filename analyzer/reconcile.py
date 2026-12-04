"""Groups evidence into one Dependency per package and decides status and version certainty.

Still basic (the full decision table of spec 5.10 arrives in M9):
- only names a project declares directly become dependencies; names seen only in lockfiles or
  constraints files are dependencies of dependencies and are just counted (transitive_counts);
- no imports are scanned yet, so every status is 'Unable to determine'.
"""

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.models import Dependency, Evidence
from analyzer.normalize import normalize_python_name

STATUS_UNABLE = "Unable to determine"
NOTE_NO_IMPORTS = (
    "Source-code imports are not analyzed yet, so it is unknown whether this dependency is used."
)
UNKNOWN_VERSION_TAGS = frozenset({"env-var", "local", "url"})


def is_declaration(item: Evidence) -> bool:
    """True for a real declaration (not a lockfile entry and not a '-c' constraint)."""
    return item.kind == "declared" and "constraint" not in item.tags


def group_evidence(evidence: list[Evidence]) -> dict[tuple[str, str], list[Evidence]]:
    """Group evidence by (project, normalized name), keeping file order inside each group."""
    groups: dict[tuple[str, str], list[Evidence]] = {}
    for item in evidence:
        key = (item.project_id, normalize_python_name(item.raw_name))
        groups.setdefault(key, []).append(item)
    return groups


def reconcile(evidence: list[Evidence]) -> list[Dependency]:
    """One Dependency per directly declared package; sorted by project, then name."""
    dependencies = [
        build_dependency(project_id, name, items)
        for (project_id, name), items in group_evidence(evidence).items()
        if any(is_declaration(item) for item in items)
    ]
    return sorted(dependencies, key=lambda dependency: (dependency.project_id, dependency.name))


def transitive_counts(evidence: list[Evidence]) -> dict[str, int]:
    """Per project: how many names appear only in lockfiles/constraints (not declared directly)."""
    counts: dict[str, int] = {}
    for (project_id, _), items in group_evidence(evidence).items():
        if not any(is_declaration(item) for item in items):
            counts[project_id] = counts.get(project_id, 0) + 1
    return counts


def build_dependency(project_id: str, name: str, items: list[Evidence]) -> Dependency:
    """Turn all the evidence for one package in one project into a Dependency."""
    declarations = [item for item in items if is_declaration(item)]
    certainty, source, resolved = version_certainty(items)
    return Dependency(
        name=name,
        ecosystem="python",
        project_id=project_id,
        scopes=sorted({item.scope for item in declarations}),
        status=STATUS_UNABLE,
        observed=False,
        version_certainty=certainty,
        version_source=source,
        resolved_version=resolved,
        declared_specs=sorted({item.version_spec for item in declarations if item.version_spec}),
        evidence=items,
        notes=[NOTE_NO_IMPORTS],
    )


def version_certainty(items: list[Evidence]) -> tuple[str, str, str | None]:
    """Return (certainty, version source, exact version or None); the first rule that fits wins.

    exact: lockfile pin > git commit > pin in a manifest > pin in a constraints file;
    constrained: any version range; unbounded: a git branch, or no version at all;
    unknown: only versions we cannot know (environment variable, local path, plain URL).
    """
    declarations = [item for item in items if is_declaration(item)]
    constraints = [item for item in items if "constraint" in item.tags]
    for item in items:
        version = exact_pin(item.version_spec) if "lock-entry" in item.tags else None
        if version is not None:
            return "exact", "lockfile", version
    for item in declarations:
        if "git-commit" in item.tags:
            return "exact", "git commit", item.ref
    for group, label in ((declarations, "pinned in manifest"), (constraints, "constraints file")):
        for item in group:
            version = exact_pin(item.version_spec)
            if version is not None:
                return "exact", label, version
    if any(item.version_spec for item in declarations):
        return "constrained", "range in manifest", None
    if any(item.version_spec for item in constraints):
        return "constrained", "range in constraints file", None
    if any("git-branch" in item.tags for item in declarations):
        return "unbounded", "git branch", None
    if declarations and all(UNKNOWN_VERSION_TAGS & set(item.tags) for item in declarations):
        return "unknown", "unable to determine", None
    return "unbounded", "none", None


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
