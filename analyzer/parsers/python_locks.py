"""Parsers for Python lockfiles (spec 5.5): Pipfile.lock, poetry.lock and uv.lock.

A lockfile is the "receipt": the exact version of every package that was installed, including
dependencies of dependencies. Every entry becomes 'resolved' Evidence tagged 'lock-entry'; the
reconciler keeps only names the project declares directly and counts the rest as transitive.
"""

import json
import posixpath
import re
import tomllib
from typing import Any

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.common import (
    UrlInfo,
    describe_url,
    find_line,
    git_info,
    malformed_file_issue,
    redact,
)

PIPFILE_LOCK_SECTIONS = {"default": "runtime", "develop": "dev"}
LOCAL_UV_SOURCES = ("editable", "virtual", "directory", "path")


def parse_pipfile_lock(
    path: str, text: str, project: Project
) -> tuple[list[Evidence], list[Issue]]:
    """Read Pipfile.lock (JSON): 'default' entries are runtime, 'develop' entries are dev."""
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError as error:
        return [], [malformed_file_issue(path, str(error))]
    if not isinstance(data, dict):
        return [], [malformed_file_issue(path, "expected a JSON object at the top")]
    evidence: list[Evidence] = []
    lines = text.splitlines()
    for section, scope in PIPFILE_LOCK_SECTIONS.items():
        entries = data.get(section)
        if not isinstance(entries, dict):
            continue
        for name, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            line = find_line(text, name, f'"{section}"')
            evidence.append(
                lock_evidence(
                    name,
                    str(entry.get("version", "")),
                    entry_source(entry),
                    path,
                    line,
                    lines[line - 1].strip(),
                    project,
                    scope,
                    "pipfile-lock",
                    markers=entry.get("markers", ""),
                )  # fmt: skip
            )
    return evidence, []


def parse_poetry_lock(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read poetry.lock (TOML): one [[package]] table per installed package.

    Scope: old files say category = "dev"; newer ones list groups (anything without "main"
    is dev).
    """
    packages, problem = read_toml_packages(path, text)
    if problem is not None:
        return [], [problem]
    evidence: list[Evidence] = []
    finder = NameLineFinder(text)
    for package in packages:
        name, version = str(package["name"]), str(package.get("version", ""))
        line = finder.next_line(name)
        evidence.append(
            lock_evidence(
                name,
                f"=={version}" if version else "",
                poetry_source(package),
                path,
                line,
                finder.text_of(line),
                project,
                poetry_scope(package),
                "poetry-lock",
                markers=package.get("markers", ""),
            )  # fmt: skip
        )
    return evidence, []


def poetry_scope(package: dict[str, Any]) -> str:
    """'dev' when the lockfile says the package belongs only to non-main groups."""
    if package.get("category") == "dev":
        return "dev"
    groups = package.get("groups")
    if isinstance(groups, list) and groups and "main" not in groups:
        return "dev"
    return "runtime"


def poetry_source(package: dict[str, Any]) -> UrlInfo:
    """Where a poetry.lock package comes from: git (with the commit Poetry resolved), path, URL."""
    source = package.get("source")
    if not isinstance(source, dict):
        return UrlInfo()
    kind, url = source.get("type"), str(source.get("url", ""))
    if kind == "git":
        ref = source.get("resolved_reference") or source.get("reference") or ""
        return git_info(url, str(ref))
    if kind in ("directory", "file"):
        return UrlInfo(["local"], url)
    if kind == "url":
        return describe_url(url)
    return UrlInfo()


def parse_uv_lock(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read uv.lock (TOML). The project's own entry (source = {editable/virtual = "."}) is skipped.

    uv.lock does not say which group a package belongs to, so lock entries have no scope; the
    reconciler takes scopes from the declarations anyway.
    """
    packages, problem = read_toml_packages(path, text)
    if problem is not None:
        return [], [problem]
    evidence: list[Evidence] = []
    finder = NameLineFinder(text)
    folder = posixpath.dirname(path)
    for package in packages:
        name, version = str(package["name"]), str(package.get("version", ""))
        line = finder.next_line(name)
        info = uv_source(package)
        if "local" in info.tags:
            if posixpath.normpath(posixpath.join(folder, info.location)) == project.path:
                continue  # the project itself
        evidence.append(
            lock_evidence(
                name,
                f"=={version}" if version else "",
                info,
                path,
                line,
                finder.text_of(line),
                project,
                "",
                "uv-lock",
            )  # fmt: skip
        )
    return evidence, []


def uv_source(package: dict[str, Any]) -> UrlInfo:
    """Where a uv.lock package comes from. git = "https://host/repo?rev=main#<commit sha>"."""
    source = package.get("source")
    if not isinstance(source, dict):
        return UrlInfo()
    if "git" in source:
        url, _, commit = str(source["git"]).partition("#")
        return git_info(url.split("?", 1)[0], commit)
    for key in LOCAL_UV_SOURCES:
        if key in source:
            return UrlInfo(["local"], str(source[key]))
    if "url" in source:
        return describe_url(str(source["url"]))
    return UrlInfo()


def read_toml_packages(path: str, text: str) -> tuple[list[dict[str, Any]], Issue | None]:
    """The [[package]] tables of a TOML lockfile that have a name (or a MALFORMED_FILE issue)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return [], malformed_file_issue(path, str(error))
    packages = data.get("package", [])
    if not isinstance(packages, list):
        return [], malformed_file_issue(path, "'package' should be a list of tables")
    return [p for p in packages if isinstance(p, dict) and isinstance(p.get("name"), str)], None


class NameLineFinder:
    """Finds the `name = "x"` line of each [[package]] in order (names may repeat)."""

    def __init__(self, text: str) -> None:
        """Remember the lines; the search moves forward package by package."""
        self.lines = text.splitlines()
        self.cursor = 0

    def next_line(self, name: str) -> int:
        """1-based line of the next `name = "<name>"` after the previous match (1 if not found)."""
        pattern = re.compile(rf'^\s*name\s*=\s*"{re.escape(name)}"\s*$', re.IGNORECASE)
        for index in range(self.cursor, len(self.lines)):
            if pattern.match(self.lines[index]):
                self.cursor = index + 1
                return index + 1
        return 1

    def text_of(self, line: int) -> str:
        """The stripped text of a 1-based line."""
        return self.lines[line - 1].strip() if 0 < line <= len(self.lines) else ""


def entry_source(entry: dict[str, Any]) -> UrlInfo:
    """Where a Pipfile.lock entry comes from: a git repo, a local path, a URL or the index."""
    if "git" in entry:
        return git_info(str(entry["git"]), str(entry.get("ref", "")))
    if "path" in entry:
        return UrlInfo(["local"], str(entry["path"]))
    if "file" in entry:
        return describe_url(str(entry["file"]))
    return UrlInfo()


def lock_evidence(
    name: str,
    version_spec: str,
    info: UrlInfo,
    path: str,
    line: int,
    line_text: str,
    project: Project,
    scope: str,
    source_type: str,
    markers: Any = "",
) -> Evidence:
    """One 'resolved' Evidence item for a lockfile entry."""
    return Evidence(
        kind="resolved",
        raw_name=name,
        version_spec=version_spec,
        file_path=path,
        line=line,
        line_text=redact(line_text),
        project_id=project.id,
        scope=scope,
        source_type=source_type,
        tags=["lock-entry", *info.tags],
        marker=markers if isinstance(markers, str) else "",
        location=info.location,
        ref=info.ref,
    )
