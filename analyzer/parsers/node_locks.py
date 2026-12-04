"""Parsers for Node lockfiles (spec 5.6). M5a: package-lock.json and npm-shrinkwrap.json.

A lockfile is the "receipt": the exact version npm installed for every package. npm writes
two layouts:
- v2/v3 (npm 7+): a "packages" map keyed by install folder. "" is the root project,
  "packages/ui" a workspace member, "node_modules/react" an installed package, and
  "node_modules/a/node_modules/b" a second copy of b that only a needs.
- v1 (npm 5-6): a "dependencies" tree keyed by package name. It has no workspaces.

One lockfile can serve several projects (a workspace shares the root lockfile), so it is
parsed once per project. For a project we emit one 'resolved' Evidence per package that the
project can see, the way Node itself looks for packages: in its own node_modules folder first,
then in each parent folder's node_modules up to the lockfile's folder. The reconciler keeps
the names the project declares and counts the rest as transitive (owner decision: members of
a workspace each count the shared packages).
"""

import posixpath
import re
from typing import Any

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers import npm_spec
from analyzer.parsers.common import UrlInfo, read_json_object, redact

SOURCE_TYPE = "npm-lock"
ROOT_SECTIONS = {
    "dependencies": "runtime",
    "devDependencies": "dev",
    "optionalDependencies": "optional",
    "peerDependencies": "peer",
}
MODULES = "node_modules/"


def parse_npm_lock(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read package-lock.json / npm-shrinkwrap.json for one project."""
    data, problem = read_json_object(path, text)
    if problem is not None:
        return [], [problem]
    lines = KeyLines(text)
    importer = importer_path(path, project)
    packages = data.get("packages")
    if isinstance(packages, dict):
        return packages_evidence(packages, importer, path, lines, project), []
    dependencies = data.get("dependencies")
    if isinstance(dependencies, dict):
        return v1_evidence(dependencies, path, lines, project), []
    return [], []


def importer_path(lock_path: str, project: Project) -> str:
    """The project's folder relative to the lockfile's folder ('' for the lockfile's own)."""
    relative = posixpath.relpath(project.path, posixpath.dirname(lock_path) or ".")
    return "" if relative == "." else relative


def packages_evidence(
    packages: dict[str, Any], importer: str, path: str, lines: "KeyLines", project: Project
) -> list[Evidence]:
    """v2/v3: one Evidence per package the importer can see, nearest node_modules first."""
    root = packages.get(importer)
    requested = root_requests(root if isinstance(root, dict) else {})
    visible: dict[str, str] = {}  # package name → its key in "packages"
    for folder in search_folders(importer):
        prefix = f"{folder}/{MODULES}" if folder else MODULES
        for key in packages:
            name = key.removeprefix(prefix) if key.startswith(prefix) else None
            if name and MODULES not in name and name not in visible:
                visible[name] = key
    evidence: list[Evidence] = []
    for name, key in sorted(visible.items(), key=lambda item: item[1]):
        entry = packages[key]
        if not isinstance(entry, dict) or is_self_link(entry, importer):
            continue
        scope, wanted = requested.get(name, (flag_scope(entry), ""))
        evidence.append(lock_entry(name, entry, key, wanted, scope, path, lines, project))
    return evidence


def is_self_link(entry: dict[str, Any], importer: str) -> bool:
    """True for the workspace link that points back at the importer itself."""
    return bool(importer) and entry.get("link") is True and entry.get("resolved") == importer


def search_folders(importer: str) -> list[str]:
    """Folders whose node_modules Node searches, nearest first: 'a/b' → ['a/b', 'a', '']."""
    folders = [importer]
    while folders[-1]:
        folders.append(posixpath.dirname(folders[-1]))
    return folders


def root_requests(root: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """The importer's own entry: package name → (scope, range it asked for)."""
    requested: dict[str, tuple[str, str]] = {}
    for section, scope in ROOT_SECTIONS.items():
        table = root.get(section)
        if isinstance(table, dict):
            for name, spec in table.items():
                requested.setdefault(name, (scope, str(spec)))
    return requested


def flag_scope(entry: dict[str, Any]) -> str:
    """Scope from npm's flags on an entry: "dev": true → dev, "optional"/"peer" likewise."""
    for flag in ("dev", "peer", "optional"):
        if entry.get(flag) is True:
            return flag
    if entry.get("devOptional") is True:
        return "dev"
    return "runtime"


def v1_evidence(
    dependencies: dict[str, Any], path: str, lines: "KeyLines", project: Project
) -> list[Evidence]:
    """v1: the top level of the "dependencies" tree is what the root project sees."""
    evidence: list[Evidence] = []
    for name, entry in dependencies.items():
        if isinstance(entry, dict):
            evidence.append(
                lock_entry(name, entry, name, "", flag_scope(entry), path, lines, project)
            )
    return evidence


def lock_entry(
    name: str,
    entry: dict[str, Any],
    key: str,
    requested: str,
    scope: str,
    path: str,
    lines: "KeyLines",
    project: Project,
) -> Evidence:
    """One 'resolved' Evidence for a lockfile entry."""
    version, info = entry_version(entry)
    real_name = str(entry.get("name") or name)  # v2/v3 record an alias's real name here
    alias = npm_spec.ALIAS.match(version)  # v1 writes an alias as "npm:react@18.2.0"
    if alias is not None:
        real_name, version = alias.group(1), alias.group(2) or ""
    line = lines.line_of(key)
    return Evidence(
        kind="resolved",
        raw_name=real_name,
        version_spec=version,
        file_path=path,
        line=line,
        line_text=redact(lines.text_of(line)),
        project_id=project.id,
        scope=scope,
        source_type=SOURCE_TYPE,
        tags=["lock-entry", *info.tags],
        location=info.location,
        ref=info.ref,
        alias=name if real_name != name else "",
        requested=requested,
    )


def entry_version(entry: dict[str, Any]) -> tuple[str, UrlInfo]:
    """The installed version and where it came from (git commit, local folder, workspace).

    v2/v3 keep the git URL in "resolved" ('git+ssh://git@github.com/u/r.git#<sha>'); v1 puts it
    in "version". A workspace member appears as {"link": true, "resolved": "packages/ui"}.
    """
    version = str(entry.get("version", ""))
    if entry.get("link") is True:
        return "", UrlInfo(["workspace"], str(entry.get("resolved", "")))
    resolved = str(entry.get("resolved", ""))
    for source in (version, resolved):
        if source.startswith(npm_spec.GIT_PREFIXES):
            git = npm_spec.git_spec(source)
            exact = version if npm_spec.exact_version(version) else ""
            return exact, UrlInfo(git.tags, git.location, git.ref)
        if source.startswith("file:"):
            return "", UrlInfo(["local"], source.removeprefix("file:"))
    return version, UrlInfo()


class KeyLines:
    """Finds the line of a key such as "node_modules/react": { in a JSON lockfile.

    A name can appear at several depths (v1 nests dependencies of dependencies); the least
    indented one is the one we want, so that is the one remembered.
    """

    KEY = re.compile(r'^(\s*)"([^"]+)"\s*:\s*\{')

    def __init__(self, text: str) -> None:
        """Index every '"key": {' line once."""
        self.lines = text.splitlines()
        self.lines_by_key: dict[str, tuple[int, int]] = {}  # key → (indent, 1-based line)
        for index, line in enumerate(self.lines):
            match = self.KEY.match(line)
            if match is None:
                continue
            indent, key = len(match.group(1)), match.group(2)
            if key not in self.lines_by_key or indent < self.lines_by_key[key][0]:
                self.lines_by_key[key] = (indent, index + 1)

    def line_of(self, key: str) -> int:
        """1-based line of the key (1 when it can't be found, e.g. a one-line file)."""
        return self.lines_by_key.get(key, (0, 1))[1]

    def text_of(self, line: int) -> str:
        """The stripped text of a 1-based line."""
        return self.lines[line - 1].strip() if 0 < line <= len(self.lines) else ""
