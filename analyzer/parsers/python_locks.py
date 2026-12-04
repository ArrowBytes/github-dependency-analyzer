"""Parsers for Python lockfiles (spec 5.5). M4a: Pipfile.lock. (poetry.lock and uv.lock: M4b.)

A lockfile is the "receipt": the exact version of every package that was installed, including
dependencies of dependencies. Every entry becomes 'resolved' Evidence tagged 'lock-entry'; the
reconciler keeps only names the project declares directly and counts the rest as transitive.
"""

import json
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
