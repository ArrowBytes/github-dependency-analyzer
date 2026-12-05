"""Match each import to the package that provides it (spec 5.9). Nothing is downloaded.

An import name is not always the name a package is installed under: 'import yaml' needs the
package pyyaml. For every observed import this module decides:

1. Is it the project's own code? ("local") Then it is dropped: it says nothing about
   dependencies. Local means:
   - a top-level folder of the project, also under 'src/' (the "src layout"), that contains
     source files of the project's language ('mypkg/' with .py files; 'components/' with .tsx
     files, imported as 'components/Button' when tsconfig's baseUrl is 'src'); for Python
     also a top-level file ('utils.py'). Not for Node: 'src/axios.ts' is usually a wrapper
     around the real axios package, and Node never finds a file by a bare name without
     configuration;
   - for Python, a module next to the importing file when that folder is not a package (no
     __init__.py): a script or notebook folder, where Python looks first;
   - the project's own package name (pyproject.toml / setup.py / setup.cfg / package.json).
   The name of another package of this repository (another project's own name, e.g. a
   workspace member) is not dropped but gets the tag "workspace": it is the repository's own
   code, so like the standard library below it only counts when the project declares it.
2. Is it part of Python's standard library (also Python 2's old names, e.g. 'StringIO')?
   Then it gets the tag "stdlib" (Node's own modules already have the tag "builtin"). Such an
   import only counts when the project declares a package of that name (some are also
   backports on PyPI); otherwise it gives no row.
3. Which package is it? The first rule that fits wins, and the evidence records which one
   ("mapping"): "exact" (the normalized name is declared), "swap" ('_' ↔ '-' gives a declared
   name), "import map" (data/import_map.yaml), "namespace" (google.cloud.storage →
   google-cloud-storage, by the map's "namespaces") or "unmapped" (the package name is assumed
   to be the import name: "mapping uncertain").

Each import keeps its original spelling in raw_name/location; the matched, normalized package
name goes into Evidence.package, which the reconciler groups by.
"""

import functools
import posixpath
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from analyzer.github_client import Tree
from analyzer.models import Evidence, Project
from analyzer.normalize import normalize_name

MAP_FILE = Path(__file__).resolve().parents[1] / "data" / "import_map.yaml"
SOURCE_EXTENSIONS = {
    "python": (".py", ".pyi", ".pyx"),
    "node": (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"),
}
SRC_FOLDERS = ("src",)  # the "src layout": src/mypkg is imported as 'mypkg'
EXACT, SWAP, IMPORT_MAP, NAMESPACE, UNMAPPED = (
    "exact",
    "swap",
    "import map",
    "namespace",
    "unmapped",
)


@dataclass
class ImportMap:
    """data/import_map.yaml: import name → candidate packages, per ecosystem, and namespaces."""

    packages: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    namespaces: dict[str, int] = field(default_factory=dict)
    extra_stdlib: frozenset[str] = frozenset()


@functools.cache
def import_map() -> ImportMap:
    """data/import_map.yaml, read once. A single package may be written without a list."""
    data = yaml.safe_load(MAP_FILE.read_text(encoding="utf-8")) or {}
    packages = {
        ecosystem: {
            str(key): [str(v) for v in value] if isinstance(value, list) else [str(value)]
            for key, value in (data.get(ecosystem) or {}).items()
        }
        for ecosystem in ("python", "node")
    }
    namespaces = {str(key): int(value) for key, value in (data.get("namespaces") or {}).items()}
    extra = frozenset(str(name) for name in data.get("extra_stdlib") or [])
    return ImportMap(packages, namespaces, extra)


@functools.cache
def stdlib_names() -> frozenset[str]:
    """The top-level modules of Python's standard library (of the Python running the app),
    plus Python 2's old names and '_typeshed' (data/import_map.yaml "extra_stdlib")."""
    return frozenset(sys.stdlib_module_names) | {"__future__"} | import_map().extra_stdlib


def namespace_parts(module: str) -> int | None:
    """How many dotted parts make the package name for this module, by the longest namespace
    prefix in the import map ('google.cloud.storage' → 3); None if it is no namespace."""
    parts = module.split(".")
    for size in range(len(parts), 0, -1):
        found = import_map().namespaces.get(".".join(parts[:size]))
        if found is not None:
            return found
    return None


# --- the project's own code ---------------------------------------------------------------------


@dataclass
class LocalModules:
    """What counts as the project's own code: top-level names, its own package name, and the
    folders that are not Python packages (with the module names in each)."""

    top_level: set[str] = field(default_factory=set)
    own_name: str = ""
    script_folders: dict[str, set[str]] = field(default_factory=dict)

    def covers(self, item: Evidence, ecosystem: str) -> bool:
        """True if the import is the project's own code."""
        if item.raw_name in self.top_level:
            return True
        if self.own_name and normalize_name(item.raw_name, ecosystem) == self.own_name:
            return True
        folder = posixpath.dirname(item.file_path)
        return item.raw_name in self.script_folders.get(folder, set())


def module_name(name: str, extensions: tuple[str, ...]) -> str | None:
    """'utils.py' → 'utils'; None for files that are not source files."""
    stem, extension = posixpath.splitext(name)
    return stem if extension in extensions else None


def local_modules(project: Project, paths: Iterable[str]) -> LocalModules:
    """Find the project's own module names from the file list (paths of every file)."""
    extensions = SOURCE_EXTENSIONS.get(project.ecosystem, ())
    prefix = "" if project.path == "." else f"{project.path}/"
    result = LocalModules()
    files = [path for path in paths if path.startswith(prefix)]
    for path in files:
        parts = path[len(prefix) :].split("/")
        if not parts[-1].endswith(extensions):
            continue
        if parts[0] in SRC_FOLDERS and len(parts) > 1:
            result.top_level.add(parts[0])  # some projects import 'src.app' itself
            parts = parts[1:]
        if len(parts) > 1:
            result.top_level.add(parts[0])
            continue
        name = module_name(parts[0], extensions)
        if name and project.ecosystem == "python":
            result.top_level.add(name)
    if project.ecosystem == "python":
        result.script_folders = script_folders(files)
    own = project.info.get("name", "")
    result.own_name = normalize_name(own, project.ecosystem) if own else ""
    return result


def script_folders(files: list[str]) -> dict[str, set[str]]:
    """Folders without __init__.py (scripts, notebooks, pytest test folders), with the Python
    modules and packages directly inside each: there 'import helpers' finds 'helpers.py'."""
    packages = {posixpath.dirname(path) for path in files if path.endswith("__init__.py")}
    folders: dict[str, set[str]] = {}
    for path in files:
        folder, name = posixpath.split(path)
        if folder not in packages and name.endswith((".py", ".pyi")):
            folders.setdefault(folder, set()).add(posixpath.splitext(name)[0])
    for package in packages:
        parent, name = posixpath.split(package)
        if parent not in packages:
            folders.setdefault(parent, set()).add(name)
    return folders


# --- matching -----------------------------------------------------------------------------------


def swapped(name: str) -> list[str]:
    """The name with '_' and '-' exchanged ('foo_bar' → 'foo-bar'); empty if it has neither."""
    return [other for other in (name.replace("_", "-"), name.replace("-", "_")) if other != name]


def map_import(item: Evidence, ecosystem: str, declared: set[str]) -> tuple[str, str]:
    """(normalized package name, how it was matched) for one import; declared holds the
    normalized names the project declares."""
    name = normalize_name(item.raw_name, ecosystem)
    if name in declared:
        return name, EXACT
    for other in swapped(name):
        if other in declared:
            return other, SWAP
    module = module_of(item, ecosystem)
    candidates = mapped_candidates(module, ecosystem)
    if candidates:
        normalized = [normalize_name(candidate, ecosystem) for candidate in candidates]
        return next((c for c in normalized if c in declared), normalized[0]), IMPORT_MAP
    if ecosystem == "python":
        parts = namespace_parts(module)
        pieces = module.split(".")
        if parts is not None and len(pieces) >= parts:
            return normalize_name("-".join(pieces[:parts]), ecosystem), NAMESPACE
    return name, UNMAPPED


def module_of(item: Evidence, ecosystem: str) -> str:
    """What is looked up: the full Python module ('google.cloud.storage'); for Node the
    package name ('lodash', not the specifier 'lodash/fp')."""
    return (item.location or item.raw_name) if ecosystem == "python" else item.raw_name


def mapped_candidates(module: str, ecosystem: str) -> list[str]:
    """The import map's packages for the module; empty if it has none."""
    key = map_key(module, ecosystem)
    return import_map().packages[ecosystem][key] if key else []


def map_key(module: str, ecosystem: str) -> str | None:
    """The import map key for the longest dotted prefix of the module ('google.protobuf.message'
    → 'google.protobuf'); None if there is none."""
    table = import_map().packages.get(ecosystem, {})
    parts = module.split(".") if ecosystem == "python" else [module]
    for size in range(len(parts), 0, -1):
        if ".".join(parts[:size]) in table:
            return ".".join(parts[:size])
    return None


# --- the whole run ------------------------------------------------------------------------------


@dataclass
class Mapped:
    """The evidence with local imports removed and every import matched, plus counts."""

    evidence: list[Evidence]
    local_imports: int = 0


def map_imports(evidence: list[Evidence], projects: list[Project], tree: Tree) -> Mapped:
    """Drop local imports, tag stdlib imports and imports of the repository's other packages,
    and set package/mapping on every import."""
    by_id = {project.id: project for project in projects}
    paths = [entry.path for entry in tree.entries if entry.type == "blob"]
    declared: dict[tuple[str, str], set[str]] = {}
    for item in evidence:
        if item.kind in ("declared", "infrastructure") and "constraint" not in item.tags:
            ecosystem = item.ecosystem or item.project_id.split(":", 1)[0]
            key = (item.project_id, ecosystem)
            declared.setdefault(key, set()).add(normalize_name(item.raw_name, ecosystem))
    repo_packages = {
        (project.ecosystem, normalize_name(project.info["name"], project.ecosystem))
        for project in projects
        if project.info.get("name")
    }
    locals_by_project: dict[str, LocalModules] = {}
    result = Mapped(evidence=[])
    for item in evidence:
        if item.kind != "observed":
            result.evidence.append(item)
            continue
        project = by_id.get(item.project_id)
        ecosystem = item.ecosystem or item.project_id.split(":", 1)[0]
        if project is not None:
            if project.id not in locals_by_project:
                locals_by_project[project.id] = local_modules(project, paths)
            if locals_by_project[project.id].covers(item, ecosystem):
                result.local_imports += 1
                continue
        if ecosystem == "python" and item.raw_name in stdlib_names() and "stdlib" not in item.tags:
            item.tags.append("stdlib")
        name = normalize_name(item.raw_name, ecosystem)
        if (ecosystem, name) in repo_packages and "workspace" not in item.tags:
            item.tags.append("workspace")
        item.package, item.mapping = map_import(
            item, ecosystem, declared.get((item.project_id, ecosystem), set())
        )
        result.evidence.append(item)
    return result
