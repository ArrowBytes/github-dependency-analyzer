"""Parser for package.json (spec 5.6): a Node.js project's list of dependencies.

Sections: "dependencies" → runtime, "devDependencies" → dev, "peerDependencies" → peer
(optional when "peerDependenciesMeta" says so), "optionalDependencies" → optional.
"bundleDependencies" only adds a "bundled" tag. A name in two sections gives two clues; the
duplicate check comes with the observations (M10).

"scripts" are commands the project runs (e.g. "test": "jest --ci"). When a declared package's
command appears in a script, that is a "referenced" clue: the package is really used.
"engines", "packageManager" and "name" are project facts, not dependencies (project_info).
yarn "resolutions", npm "overrides" and pnpm "pnpm.overrides" force a version whatever the
packages ask for; override_names lists the packages they name.
"""

import functools
import posixpath
import re
from pathlib import Path
from typing import Any

import yaml

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers import npm_spec
from analyzer.parsers.common import find_line, malformed_entry_issue, read_json_object, redact

SOURCE_TYPE = "package-json"
SECTIONS = {
    "dependencies": "runtime",
    "devDependencies": "dev",
    "peerDependencies": "peer",
    "optionalDependencies": "optional",
}
BUNDLE_KEYS = ("bundleDependencies", "bundledDependencies")  # npm accepts both spellings
SCRIPT_WORDS = re.compile(r"""[\s;&|()<>'"`]+""")
BINS_FILE = Path(__file__).resolve().parents[2] / "data" / "npm_bins.yaml"
ENTRY_HINT = 'Use a version such as "^1.2.3", "1.2.3", "*" or "github:user/repo#commit".'


def parse(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read package.json; return declared + referenced Evidence and an Issue per bad entry."""
    data, problem = read_json_object(path, text)
    if problem is not None:
        return [], [problem]
    lines = text.splitlines()
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    for section, scope in SECTIONS.items():
        table = data.get(section)
        if table is None:
            continue
        if not isinstance(table, dict):
            issues.append(
                malformed_entry_issue(path, section, "it should map names to versions", ENTRY_HINT)
            )
            continue
        for name, spec in table.items():
            line = find_line(text, name, f'"{section}"')
            found, issue = declared_evidence(name, spec, section, scope, data, path, project)
            if found is not None:
                found.line = line
                found.line_text = redact(lines[line - 1].strip()) if lines else ""
                evidence.append(found)
            if issue is not None:
                issues.append(issue)
    mark_bundled(data, evidence)
    evidence.extend(script_references(path, text, data, evidence, project))
    return evidence, issues


def declared_evidence(
    name: str,
    spec: Any,
    section: str,
    scope: str,
    data: dict[str, Any],
    path: str,
    project: Project,
) -> tuple[Evidence | None, Issue | None]:
    """One entry of a dependency section → declared Evidence (line is filled in by parse)."""
    if not isinstance(spec, str):
        return None, malformed_entry_issue(path, name, "its version is not text", ENTRY_HINT)
    info = npm_spec.classify(spec)
    if info.kind == npm_spec.INVALID:
        problem = f"'{spec}' is not an npm version, range, tag or location"
        return None, malformed_entry_issue(path, name, problem, ENTRY_HINT)
    tags = list(info.tags)
    if section == "peerDependencies" and optional_peer(data, name):
        scope = "optional"
        tags.append("peer")
    return Evidence(
        kind="declared",
        raw_name=info.real_name or name,
        version_spec=info.version_spec,
        file_path=path,
        line=1,
        line_text="",
        project_id=project.id,
        scope=scope,
        source_type=SOURCE_TYPE,
        tags=tags,
        location=info.location,
        ref=info.ref,
        alias=name if info.real_name else "",
        requested=spec.strip(),  # the exact text, to find the matching lockfile entry
    ), None


def optional_peer(data: dict[str, Any], name: str) -> bool:
    """True if "peerDependenciesMeta": {name: {"optional": true}}."""
    meta = data.get("peerDependenciesMeta")
    entry = meta.get(name) if isinstance(meta, dict) else None
    return isinstance(entry, dict) and entry.get("optional") is True


def mark_bundled(data: dict[str, Any], evidence: list[Evidence]) -> None:
    """Tag the packages listed in bundleDependencies ('true' means every runtime dependency).

    Only entries from "dependencies" and "optionalDependencies" can be bundled, so a dev copy
    of the same name is left alone.
    """
    installable = [
        item
        for item in evidence
        if item.scope == "runtime" or (item.scope == "optional" and "peer" not in item.tags)
    ]
    for key in BUNDLE_KEYS:
        value = data.get(key)
        for item in installable:
            installed = item.alias or item.raw_name
            if (value is True and item.scope == "runtime") or (
                isinstance(value, list) and installed in value
            ):
                if "bundled" not in item.tags:
                    item.tags.append("bundled")


def script_references(
    path: str, text: str, data: dict[str, Any], declared: list[Evidence], project: Project
) -> list[Evidence]:
    """A 'referenced' clue for every (script, declared package) where the script runs its command.

    Commands are matched as whole words, so "jest --ci", "npx eslint ." and
    "node_modules/.bin/tsc" all count; "jester" does not count for jest.
    """
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return []
    lines = text.splitlines()
    packages = list(dict.fromkeys(item.raw_name for item in declared))
    found: list[Evidence] = []
    for script, command in scripts.items():
        if not isinstance(command, str):
            continue
        words = {command_name(word) for word in SCRIPT_WORDS.split(command) if word}
        for package in packages:
            if bin_names(package) & words:
                line = find_line(text, script, '"scripts"')
                found.append(
                    Evidence(
                        kind="referenced",
                        raw_name=package,
                        version_spec="",
                        file_path=path,
                        line=line,
                        line_text=redact(lines[line - 1].strip()),
                        project_id=project.id,
                        scope="",
                        source_type=SOURCE_TYPE,
                        tags=["script"],
                        location=script,
                    )
                )
    return found


def command_name(word: str) -> str:
    """The command a script word runs: 'node_modules/.bin/tsc' → 'tsc'.

    A scoped package name such as '@types/jest' is kept whole: it is not the 'jest' command.
    """
    return word if word.startswith("@") else posixpath.basename(word)


def bin_names(package: str) -> set[str]:
    """The commands a package installs: its own name (unscoped only) plus data/npm_bins.yaml."""
    name = package.lower()
    commands = set(known_bins().get(name, []))
    if not name.startswith("@"):
        commands.add(name)
    return commands


@functools.cache
def known_bins() -> dict[str, list[str]]:
    """data/npm_bins.yaml: package name → its command names (read once)."""
    data = yaml.safe_load(BINS_FILE.read_text(encoding="utf-8")) or {}
    return {
        str(name).lower(): [str(command) for command in commands] for name, commands in data.items()
    }


def project_info(text: str) -> dict[str, str]:
    """Project facts that are not dependencies: name, engines.<tool>, packageManager."""
    data, problem = read_json_object("", text)
    if problem is not None:
        return {}
    info: dict[str, str] = {}
    if isinstance(data.get("name"), str):
        info["name"] = data["name"]
    engines = data.get("engines")
    if isinstance(engines, dict):
        for tool, version in sorted(engines.items()):
            if isinstance(version, str):
                info[f"engines.{tool}"] = version
    if isinstance(data.get("packageManager"), str):
        info["packageManager"] = data["packageManager"]
    return info


def override_names(text: str) -> list[str]:
    """The packages that yarn "resolutions", npm "overrides" or "pnpm.overrides" force to a
    version, sorted and in lowercase.

    Keys can name a path or a range: '**/@types/node', 'parent/child', 'pkg@^1', 'a>b'
    (pnpm) → the last package named. npm's nested overrides are read at every level.
    """
    data, problem = read_json_object("", text)
    if problem is not None:
        return []
    tables: list[Any] = [data.get("resolutions"), data.get("overrides")]
    pnpm = data.get("pnpm")
    if isinstance(pnpm, dict):
        tables.append(pnpm.get("overrides"))
    names: set[str] = set()
    while tables:
        table = tables.pop()
        if not isinstance(table, dict):
            continue
        for key, value in table.items():
            name = override_target(str(key))
            if name:
                names.add(name)
            if isinstance(value, dict):  # npm: {"parent": {"child": "1.0"}}
                tables.append(value)
    return sorted(names)


def override_target(key: str) -> str:
    """'**/@types/node' → '@types/node'; 'a/b' → 'b'; 'a>b@^1' → 'b'; 'pkg@^1' → 'pkg';
    '.' (npm's 'this package') → ''."""
    last = key.split(">")[-1].strip()
    parts = [part for part in last.split("/") if part and part != "**"]
    if len(parts) >= 2 and parts[-2].startswith("@"):
        name = f"{parts[-2]}/{parts[-1]}"
    else:
        name = parts[-1] if parts else ""
    if "@" in name[1:]:
        name = name[: name.index("@", 1)]  # drop '@range', keep a leading scope '@'
    return name.lower() if name not in ("", ".") else ""
