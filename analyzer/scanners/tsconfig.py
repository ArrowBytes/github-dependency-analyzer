"""Read the import aliases of Node projects from tsconfig.json / jsconfig.json (spec 5.8).

TypeScript lets a project give its own folders short names:

    "compilerOptions": {"paths": {"@app/*": ["src/app/*"], "utils": ["src/utils/index.ts"]}}

so 'import x from "@app/home"' means a file of the project, not an npm package. The keys of
"paths" ('@app/*', 'utils') are collected and given to the JS scanner.

These files may contain comments and trailing commas ("JSON with comments"), so comments are
removed (with the JS scanner's comment remover) and trailing commas dropped before reading.
A config can build on others: "extends": "./tsconfig.base.json" and "references":
[{"path": "./tsconfig.app.json"}]. Those are followed when they are files of this repository
(an "extends" naming an npm package, e.g. "@tsconfig/node20", is not). Every file is downloaded
once; at most MAX_ROUNDS rounds of downloads are made.
"""

import json
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Issue, Project
from analyzer.scanners.js_imports import strip_comments

CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")
TRAILING_COMMA = re.compile(r",(\s*[}\]])")
MAX_ROUNDS = 4

Downloader = Callable[[list[TreeEntry]], Downloads]


@dataclass
class ConfigFile:
    """What one tsconfig/jsconfig file says: its 'paths' keys and the configs it builds on."""

    patterns: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


@dataclass
class Aliases:
    """Alias patterns per project id, plus problems and files that could not be downloaded."""

    patterns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)


def read_config(path: str, text: str, files: set[str]) -> tuple[ConfigFile, Issue | None]:
    """The 'paths' keys of one config and the repo files it extends or references."""
    try:
        data = json.loads(TRAILING_COMMA.sub(r"\1", strip_comments(text)))
    except json.JSONDecodeError as error:
        return ConfigFile(), unreadable_issue(path, error.msg)
    if not isinstance(data, dict):
        return ConfigFile(), unreadable_issue(path, "expected a JSON object at the top")
    options = data.get("compilerOptions")
    paths = options.get("paths") if isinstance(options, dict) else None
    patterns = [str(key) for key in paths] if isinstance(paths, dict) else []
    patterns = [key for key in patterns if key.partition("*")[0]]  # '*' alone would match all
    return ConfigFile(patterns, linked_configs(path, data, files)), None


def linked_configs(path: str, data: dict[str, Any], files: set[str]) -> list[str]:
    """The repo files named by 'extends' (text or list) and 'references[].path'."""
    folder = posixpath.dirname(path)
    extends = data.get("extends")
    names = [extends] if isinstance(extends, str) else extends if isinstance(extends, list) else []
    targets = [
        with_json(posixpath.normpath(posixpath.join(folder, name)))
        for name in names
        if isinstance(name, str) and name.startswith(".")
    ]
    references = data.get("references")
    for reference in references if isinstance(references, list) else []:
        if isinstance(reference, dict) and isinstance(reference.get("path"), str):
            target = posixpath.normpath(posixpath.join(folder, reference["path"]))
            targets.append(target if target.endswith(".json") else f"{target}/tsconfig.json")
    return [target for target in targets if target in files]


def with_json(path: str) -> str:
    """'./base' → './base.json' (TypeScript adds the extension when it is missing)."""
    return path if path.endswith(".json") else f"{path}.json"


def alias_patterns(projects: list[Project], tree: Tree, download: Downloader) -> Aliases:
    """Download the configs of every Node project with source files (following extends and
    references) and collect each project's alias patterns."""
    result = Aliases()
    entries = {entry.path: entry for entry in tree.entries if entry.type == "blob"}
    starts = {
        project.id: [
            path
            for name in CONFIG_NAMES
            if (path := posixpath.normpath(posixpath.join(project.path, name))) in entries
        ]
        for project in projects
        if project.ecosystem == "node" and project.source_files
    }
    configs: dict[str, ConfigFile] = {}
    pending = sorted({path for paths in starts.values() for path in paths})
    for _ in range(MAX_ROUNDS):
        if not pending:
            break
        downloads = download([entries[path] for path in pending])
        result.issues.extend(downloads.issues)
        result.missed.extend(downloads.missed)
        for path in pending:
            config, issue = read_config(path, downloads.texts.get(path, "{}"), set(entries))
            configs[path] = config
            result.issues.extend([issue] if issue else [])
        pending = sorted({link for c in configs.values() for link in c.links} - set(configs))
    for project_id, paths in starts.items():
        result.patterns[project_id] = tuple(sorted(reachable_patterns(paths, configs)))
    return result


def reachable_patterns(starts: list[str], configs: dict[str, ConfigFile]) -> set[str]:
    """Every pattern in the start configs and the configs they lead to (loops are safe)."""
    seen: set[str] = set()
    patterns: set[str] = set()
    todo = list(starts)
    while todo:
        path = todo.pop()
        if path in seen or path not in configs:
            continue
        seen.add(path)
        patterns.update(configs[path].patterns)
        todo.extend(configs[path].links)
    return patterns


def unreadable_issue(path: str, detail: str) -> Issue:
    """TSCONFIG_UNREADABLE (info): the project's import aliases could not be read."""
    return Issue(
        code="TSCONFIG_UNREADABLE",
        severity="info",
        file=path,
        message=f"{path} could not be read ({detail}), so its import aliases are not known.",
        hint="Imports through those aliases may be counted as npm packages.",
    )
