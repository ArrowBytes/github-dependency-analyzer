"""Groups evidence into one Dependency per package and decides status and version certainty.

M1 is deliberately basic: no imports are scanned yet, so every status is 'Unable to determine'.
The full decision table (spec 5.10) arrives in M9.
"""

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.models import Dependency, Evidence
from analyzer.normalize import normalize_python_name

STATUS_UNABLE = "Unable to determine"
NOTE_NO_IMPORTS = (
    "Source-code imports are not analyzed yet, so it is unknown whether this dependency is used."
)


def reconcile(evidence: list[Evidence]) -> list[Dependency]:
    """Group evidence by (project, normalized name); return Dependencies sorted by project, name."""
    groups: dict[tuple[str, str], list[Evidence]] = {}
    for item in evidence:
        key = (item.project_id, normalize_python_name(item.raw_name))
        groups.setdefault(key, []).append(item)
    dependencies = [
        build_dependency(project_id, name, items) for (project_id, name), items in groups.items()
    ]
    return sorted(dependencies, key=lambda dependency: (dependency.project_id, dependency.name))


def build_dependency(project_id: str, name: str, items: list[Evidence]) -> Dependency:
    """Turn all the evidence for one package in one project into a Dependency."""
    specs = sorted({item.version_spec for item in items if item.version_spec})
    certainty, source, resolved = version_certainty(specs)
    return Dependency(
        name=name,
        ecosystem="python",
        project_id=project_id,
        scopes=sorted({item.scope for item in items}),
        status=STATUS_UNABLE,
        observed=False,
        version_certainty=certainty,
        version_source=source,
        resolved_version=resolved,
        declared_specs=specs,
        evidence=items,
        notes=[NOTE_NO_IMPORTS],
    )


def version_certainty(specs: list[str]) -> tuple[str, str, str | None]:
    """Return (certainty, version source, exact version or None) for a package's version specs."""
    for spec in specs:
        version = exact_pin(spec)
        if version is not None:
            return "exact", "pinned in manifest", version
    if specs:
        return "constrained", "range in manifest", None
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
