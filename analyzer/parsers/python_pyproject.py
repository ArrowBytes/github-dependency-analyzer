"""Parser for pyproject.toml (spec 5.5). One file, several tools' formats:

  [project] dependencies                 PEP 621 runtime dependencies (PEP 508 strings)
  [project.optional-dependencies]        extras: optional, or dev/test by group name
  [dependency-groups]                    PEP 735 groups: dev, or test by group name
  [build-system] requires                needed to build the package: scope "build"
  [tool.poetry.dependencies]             Poetry (table form; 'python' is skipped)
  [tool.poetry.dev-dependencies]         old Poetry dev dependencies
  [tool.poetry.group.<name>.dependencies] Poetry groups: dev, or test by group name
  [tool.uv] dev-dependencies             uv dev dependencies

Poetry versions are converted to PEP 440 ('^1.2' → '>=1.2,<2.0'). TOML gives no line numbers,
so lines are found by searching the text (best effort).
"""

import posixpath
import tomllib
from dataclasses import dataclass, field
from typing import Any

from analyzer.models import Evidence, Issue, NotAnalyzed, Project
from analyzer.parsers.common import (
    UrlInfo,
    describe_url,
    find_entry_line,
    find_line,
    git_info,
    malformed_entry_issue,
    malformed_file_issue,
    poetry_spec,
    redact,
    requirement_evidence,
    scope_from_name,
)

PEP621 = "pyproject"
POETRY = "poetry"
UV = "uv"
GROUP_TAG = "group"  # entry of a PEP 735 dependency group or a Poetry group
POETRY_HINT = 'Use a Poetry version like "^1.2", ">=1.0,<2" or "1.2.3".'
DYNAMIC_KEYS = ("dependencies", "optional-dependencies")


@dataclass
class Collector:
    """The file being read and everything found in it so far."""

    path: str
    text: str
    project: Project
    lines: list[str] = field(init=False)
    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Split the text into lines once."""
        self.lines = self.text.splitlines()

    def add(self, found: Evidence | None, problem: Issue | None) -> None:
        """Keep a parser result (either part may be None)."""
        if found is not None:
            self.evidence.append(found)
        if problem is not None:
            self.issues.append(problem)

    def tag_since(self, start: int, tag: str) -> None:
        """Add tag to every evidence item found since len(self.evidence) was start."""
        for item in self.evidence[start:]:
            item.tags.append(tag)

    def line_text(self, line: int) -> str:
        """The text of a 1-based line ('' if out of range), with credentials removed."""
        return redact(self.lines[line - 1].strip()) if 0 < line <= len(self.lines) else ""


def parse(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read pyproject.toml; return one Evidence per declared dependency and any issues."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return [], [malformed_file_issue(path, str(error))]
    collector = Collector(path, text, project)
    read_pep621(table(data, "project"), collector)
    read_dependency_groups(table(data, "dependency-groups"), collector)
    build = table(data, "build-system")
    read_strings(build.get("requires"), "[build-system]", "requires", "build", PEP621, collector)
    tool = table(data, "tool")
    read_poetry(table(tool, "poetry"), collector)
    uv = table(tool, "uv")
    read_strings(uv.get("dev-dependencies"), "[tool.uv]", "dev-dependencies", "dev", UV, collector)
    check_dynamic(data, collector)
    return collector.evidence, collector.issues


def project_name(text: str) -> str | None:
    """The project's own package name: [project].name, else [tool.poetry].name (spec 5.9)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    for name in (
        table(data, "project").get("name"),
        table(table(data, "tool"), "poetry").get("name"),
    ):
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def find_not_analyzed(path: str, text: str) -> list[NotAnalyzed]:
    """Sections we recognise but can't read yet: PDM's own dev-dependencies (spec 5.4)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []  # parse() reports the broken file
    pdm = table(table(data, "tool"), "pdm")
    if "dev-dependencies" not in pdm:
        return []
    return [NotAnalyzed(path, "PDM dev-dependencies ([tool.pdm]): format not supported yet")]


def table(data: Any, key: str) -> dict[str, Any]:
    """data[key] if it is a TOML table, else an empty dict (so odd files never crash us)."""
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, dict) else {}


# --- PEP 508 string lists (PEP 621, PEP 735, build-system, uv) --------------------------------


def read_pep621(project_table: dict[str, Any], collector: Collector) -> None:
    """[project] dependencies (runtime) and optional-dependencies (by group name)."""
    read_strings(
        project_table.get("dependencies"), "[project]", "dependencies", "runtime", PEP621, collector
    )
    groups = project_table.get("optional-dependencies")
    if isinstance(groups, dict):
        header = "[project.optional-dependencies]"
        for group, values in groups.items():
            scope = scope_from_name(group, "optional")
            read_strings(values, header, group, scope, PEP621, collector)


def read_dependency_groups(groups: dict[str, Any], collector: Collector) -> None:
    """PEP 735 groups. {include-group = "x"} entries are skipped: group x is read on its own.

    Each entry gets the tag "group": a group is a separate install set, so the same package
    in two groups is not a duplicate declaration (OBS-09).
    """
    for group, values in groups.items():
        scope = scope_from_name(group, "dev")
        start = len(collector.evidence)
        read_strings(values, "[dependency-groups]", group, scope, PEP621, collector)
        collector.tag_since(start, GROUP_TAG)


def read_strings(
    values: Any, header: str, key: str, scope: str, source_type: str, collector: Collector
) -> None:
    """Read a TOML list of PEP 508 strings found under `header`, key `key`."""
    if not isinstance(values, list):
        return
    for value in values:
        if not isinstance(value, str):
            continue
        line = find_entry_line(collector.text, value, header, key)
        collector.add(
            *requirement_evidence(
                value,
                collector.path,
                line,
                collector.line_text(line),
                collector.project,
                scope,
                source_type,
            )  # fmt: skip
        )


# --- Poetry -----------------------------------------------------------------------------------


def read_poetry(poetry: dict[str, Any], collector: Collector) -> None:
    """[tool.poetry] dependencies, dev-dependencies and group.<name>.dependencies."""
    sections = [
        ("[tool.poetry.dependencies]", table(poetry, "dependencies"), "runtime"),
        ("[tool.poetry.dev-dependencies]", table(poetry, "dev-dependencies"), "dev"),
    ]
    for name, group in table(poetry, "group").items():
        header = f"[tool.poetry.group.{name}.dependencies]"
        sections.append((header, table(group, "dependencies"), scope_from_name(name, "dev")))
    for header, entries, scope in sections:
        start = len(collector.evidence)
        for name, value in entries.items():
            if name.lower() == "python":
                continue  # the Python version itself, not a package
            line = find_line(collector.text, name, header)
            for item in value if isinstance(value, list) else [value]:  # list = several constraints
                collector.add(*poetry_entry(name, item, line, scope, collector))
        if header.startswith("[tool.poetry.group."):
            collector.tag_since(start, GROUP_TAG)  # a named group: see read_dependency_groups


def poetry_entry(
    name: str, value: Any, line: int, scope: str, collector: Collector
) -> tuple[Evidence | None, Issue | None]:
    """One Poetry dependency: "^1.2" or a table like {version, extras, optional, git, path}."""
    if isinstance(value, str):
        value = {"version": value}
    if not isinstance(value, dict):
        return None, malformed_entry_issue(
            collector.path, name, "its value is neither text nor a table", POETRY_HINT
        )
    spec = poetry_spec(str(value.get("version", "*")))
    if spec is None:
        problem = f"version '{value['version']}' can't be converted to a standard range"
        return None, malformed_entry_issue(collector.path, name, problem, POETRY_HINT)
    info = UrlInfo()
    if "git" in value:
        ref = value.get("rev") or value.get("tag") or value.get("branch") or ""
        info = git_info(str(value["git"]), str(ref))
    elif "path" in value:
        local = str(value["path"])
        folder = posixpath.dirname(collector.path)
        if posixpath.normpath(posixpath.join(folder, local)) == collector.project.path:
            return None, None  # the project installing itself
        info = UrlInfo(["local"], local)
    elif "url" in value:
        info = describe_url(str(value["url"]))
    tags = list(info.tags)
    if value.get("develop") is True:
        tags.append("editable")
    if value.get("optional") is True and scope == "runtime":
        scope = "optional"
    extras = value.get("extras", [])
    markers = value.get("markers", "")
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path=collector.path,
        line=line,
        line_text=collector.line_text(line),
        project_id=collector.project.id,
        scope=scope,
        source_type=POETRY,
        tags=tags,
        extras=sorted(str(extra) for extra in extras) if isinstance(extras, list) else [],
        marker=markers if isinstance(markers, str) else "",
        location=info.location,
        ref=info.ref,
    ), None


# --- dynamic dependencies ---------------------------------------------------------------------


def check_dynamic(data: dict[str, Any], collector: Collector) -> None:
    """[project] dynamic = ["dependencies"]: the list lives elsewhere (owner decision 9)."""
    dynamic = table(data, "project").get("dynamic")
    if not isinstance(dynamic, list):
        return
    keys = [key for key in DYNAMIC_KEYS if key in dynamic]
    if not keys:
        return
    files = dynamic_files(data)
    hint = "The build tool computes them, so they can't be read from this file."
    if files:
        hint += f" They come from {', '.join(files)}; requirements*.txt files are analyzed too."
    collector.issues.append(
        Issue(
            code="DYNAMIC_DEPENDENCIES",
            severity="info",
            file=collector.path,
            message=f"{collector.path} marks {' and '.join(keys)} as dynamic.",
            hint=hint,
        )
    )


def dynamic_files(data: dict[str, Any]) -> list[str]:
    """Files setuptools reads dynamic dependencies from ([tool.setuptools.dynamic])."""
    dynamic = table(table(table(data, "tool"), "setuptools"), "dynamic")
    files = table(dynamic, "dependencies").get("file", [])
    if isinstance(files, str):
        files = [files]
    return [str(item) for item in files] if isinstance(files, list) else []
