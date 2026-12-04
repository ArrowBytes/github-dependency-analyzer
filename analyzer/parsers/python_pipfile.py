"""Parser for Pipfile (spec 5.5): Pipenv's TOML manifest.

[packages] are runtime dependencies, [dev-packages] are dev. A value is either a version string
("*", "==1.2", ">=1,<2") or a table such as {version = "==1.2", extras = ["x"]},
{git = "https://...", ref = "v1"}, {path = "./lib", editable = true}.
"""

import posixpath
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
    spec_from_text,
)

SOURCE_TYPE = "pipfile"
SECTIONS = {"packages": "runtime", "dev-packages": "dev"}


def parse(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read a Pipfile; return one Evidence per package and an Issue per unreadable entry."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return [], [malformed_file_issue(path, str(error))]
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    lines = text.splitlines()
    for section, scope in SECTIONS.items():
        table = data.get(section)
        if not isinstance(table, dict):
            continue
        for name, value in table.items():
            line = find_line(text, name, f"[{section}]")
            found, problem = read_entry(name, value, path, project)
            if found is not None:
                found.line = line
                found.line_text = redact(lines[line - 1].strip())
                found.scope = scope
                evidence.append(found)
            if problem is not None:
                issues.append(problem)
    return evidence, issues


def read_entry(
    name: str, value: Any, path: str, project: Project
) -> tuple[Evidence | None, Issue | None]:
    """One package entry (string or table) → Evidence (line and scope are filled in by parse)."""
    if isinstance(value, str):
        value = {"version": value}
    if not isinstance(value, dict):
        return None, bad_entry_issue(path, name, "its value is neither text nor a table")
    spec = spec_from_text(str(value.get("version", "*")))
    if spec is None:
        return None, bad_entry_issue(path, name, f"version '{value['version']}' is not valid")
    info = UrlInfo()
    if "git" in value:
        info = git_info(str(value["git"]), str(value.get("ref", "")))
    elif "path" in value:
        local = str(value["path"])
        folder = posixpath.dirname(path)
        if posixpath.normpath(posixpath.join(folder, local)) == project.path:
            return None, None  # the project installing itself
        info = UrlInfo(["local"], local)
    elif "file" in value:
        info = describe_url(str(value["file"]))
    tags = list(info.tags)
    if value.get("editable") is True:
        tags.append("editable")
    extras = value.get("extras", [])
    markers = value.get("markers", "")
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path=path,
        line=1,
        line_text="",
        project_id=project.id,
        scope="runtime",
        source_type=SOURCE_TYPE,
        tags=tags,
        extras=sorted(str(extra) for extra in extras) if isinstance(extras, list) else [],
        marker=markers if isinstance(markers, str) else "",
        location=info.location,
        ref=info.ref,
    ), None


def bad_entry_issue(path: str, name: str, problem: str) -> Issue:
    """Issue for one package entry that can't be read."""
    return Issue(
        code="MALFORMED_ENTRY",
        severity="warning",
        file=path,
        message=f"Entry '{name}' could not be read: {problem}.",
        hint='Use a version like "==1.2", "*" or a table such as {version = ">=1.0"}.',
    )
