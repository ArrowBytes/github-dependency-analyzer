"""Parser for requirements*.txt files (spec 5.5): every pip line that names a dependency.

pip's file format in short: one requirement per line; '#' starts a comment; a line ending in
'\\' continues on the next line; lines starting with '-' are options. The options that matter:
  -r other.txt   include another requirements file    (followed by the pipeline, see find_includes)
  -c other.txt   constraints: version info only, not a declaration
  -e target      editable install (usually a local folder or a git URL)
Other options (--index-url, --hash, ...) name no dependency and are skipped.
"""

import posixpath
import re
from dataclasses import dataclass

from packaging.requirements import InvalidRequirement, Requirement

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.common import (
    UrlInfo,
    describe_url,
    egg_name,
    name_from_path,
    redact,
    scope_from_name,
)

SOURCE_TYPE = "requirements"
# A '#' starts a comment at the start of a line or after whitespace (pip's rule),
# so '#' inside a URL such as 'git+https://...#egg=x' is kept.
COMMENT_PATTERN = re.compile(r"(^|\s)#.*$")
OPTION_PATTERN = re.compile(r"(--[A-Za-z-]+|-[A-Za-z])\s*=?\s*(.*)")
PER_REQUIREMENT_OPTIONS = re.compile(r"\s+--")  # 'flask==3.0 --hash=sha256:...'
ENV_VAR = re.compile(r"\$\{[A-Za-z0-9_]+\}")
LEADING_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
URL_START = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
TRAILING_EXTRAS = re.compile(r"\[[^\]]*\]$")
INCLUDE_OPTIONS = {
    "-r": "requirement",
    "--requirement": "requirement",
    "-c": "constraint",
    "--constraint": "constraint",
}
EDITABLE_OPTIONS = frozenset({"-e", "--editable"})


@dataclass
class LogicalLine:
    """One pip line after joining '\\' continuations. number is its first physical line."""

    number: int
    text: str
    content: str


@dataclass
class Include:
    """An '-r' (kind 'requirement') or '-c' (kind 'constraint') line and its target as written."""

    kind: str
    target: str
    line: int


@dataclass
class Context:
    """What every line of one file shares: where it is, its project, scope and constraint flag."""

    path: str
    project: Project
    scope: str
    constraint: bool


def parse(
    path: str, text: str, project: Project, scope: str | None = None, constraint: bool = False
) -> tuple[list[Evidence], list[Issue]]:
    """Read a requirements file; return one Evidence per dependency and an Issue per bad line.

    scope defaults to the hint in the file name (dev/test/runtime). constraint=True marks a file
    reached through '-c': its entries give version information only.
    """
    scope = scope or scope_from_name(file_name(path), "runtime")
    context = Context(path, project, scope, constraint)
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    for line in logical_lines(text):
        if not line.content:
            continue
        editable = False
        target = line.content
        if target.startswith("-"):
            option, value = split_option(target)
            if option not in EDITABLE_OPTIONS:
                continue  # -r/-c are followed by the pipeline; other options name no dependency
            editable, target = True, value
        found, problem = read_target(target, editable, line, context)
        if found is not None:
            evidence.append(found)
        if problem is not None:
            issues.append(problem)
    return evidence, issues


def find_includes(text: str) -> list[Include]:
    """Every '-r' / '-c' line of a requirements file, in file order."""
    includes: list[Include] = []
    for line in logical_lines(text):
        if line.content.startswith("-"):
            option, value = split_option(line.content)
            if option in INCLUDE_OPTIONS and value:
                includes.append(Include(INCLUDE_OPTIONS[option], value, line.number))
    return includes


def resolve_include(including_path: str, include: Include) -> str | Issue:
    """The repository path an include points to, or an Issue if it can't be followed.

    URLs are never fetched (remote-only rule: we only read files of the analyzed commit).
    """
    if URL_START.match(include.target):
        return include_issue(
            "INCLUDE_NOT_FETCHED",
            including_path,
            include,
            "is a URL; only files inside the repository are read.",
        )
    folder = posixpath.dirname(including_path)
    resolved = posixpath.normpath(posixpath.join(folder, include.target))
    if include.target.startswith("/") or resolved == ".." or resolved.startswith("../"):
        return include_issue(
            "INCLUDE_NOT_FOUND", including_path, include, "points outside the repository."
        )
    return resolved


def logical_lines(text: str) -> list[LogicalLine]:
    """Split text into pip lines: join '\\' continuations and strip comments."""
    lines: list[LogicalLine] = []
    parts: list[str] = []
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        if not parts:
            start = number
        if raw.endswith("\\") and not raw.lstrip().startswith("#"):
            parts.append(raw[:-1])
            continue
        parts.append(raw)
        joined = "".join(parts)
        lines.append(LogicalLine(start, joined.strip(), strip_comment(joined)))
        parts = []
    if parts:  # the file ended with a '\'
        joined = "".join(parts)
        lines.append(LogicalLine(start, joined.strip(), strip_comment(joined)))
    return lines


def strip_comment(line: str) -> str:
    """Remove a trailing '# comment' and surrounding spaces."""
    return COMMENT_PATTERN.sub("", line).strip()


def split_option(content: str) -> tuple[str, str]:
    """'-r dev.txt' / '-rdev.txt' / '--requirement=dev.txt' → ('-r'/'--requirement', 'dev.txt')."""
    match = OPTION_PATTERN.match(content)
    if match is None:
        return content, ""
    return match.group(1), match.group(2).strip()


def file_name(path: str) -> str:
    """The last part of a path."""
    return posixpath.basename(path)


# --- one requirement --------------------------------------------------------------------------


def read_target(
    target: str, editable: bool, line: LogicalLine, context: Context
) -> tuple[Evidence | None, Issue | None]:
    """One requirement (or -e value) → Evidence, an Issue, or nothing (the project itself)."""
    target = PER_REQUIREMENT_OPTIONS.split(target, maxsplit=1)[0].strip()
    if not target:
        return None, None
    if ENV_VAR.search(target):
        return env_var_target(target, editable, line, context)
    if URL_START.match(target) or target.startswith(("git+", "git@", "file:")):
        return url_target(target, editable, line, context)
    if is_local_path(target, editable):
        return local_target(target, editable, line, context)
    try:
        requirement = Requirement(target)
    except InvalidRequirement as error:
        return None, malformed_line_issue(context.path, line.number, target, error)
    info = describe_url(requirement.url) if requirement.url else UrlInfo()
    return make_evidence(
        requirement.name, str(requirement.specifier), editable, line, context,
        info=info, extras=sorted(requirement.extras),
        marker=str(requirement.marker) if requirement.marker else "",
    ), None  # fmt: skip


def is_local_path(target: str, editable: bool) -> bool:
    """pip treats '.', './x', '/x', 'libs/x' (and any non-URL -e value) as a local path."""
    if " @ " in target:
        return False
    return editable or target.startswith((".", "/", "~")) or "/" in target


def url_target(
    target: str, editable: bool, line: LogicalLine, context: Context
) -> tuple[Evidence | None, Issue | None]:
    """A bare URL line: git+https://...#egg=name, https://.../pkg.tar.gz, file:..."""
    info = describe_url(target)
    if info.name_guess is None:
        return None, unnamed_issue(context.path, line.number, target)
    return make_evidence(info.name_guess, "", editable, line, context, info=info), None


def local_target(
    target: str, editable: bool, line: LogicalLine, context: Context
) -> tuple[Evidence | None, Issue | None]:
    """A local folder or archive. '-e .' (the project installing itself) is skipped."""
    path_text = TRAILING_EXTRAS.sub("", target.split("#", 1)[0])
    folder = posixpath.dirname(context.path)
    resolved = posixpath.normpath(posixpath.join(folder, path_text))
    if resolved == context.project.path:
        return None, None
    name = egg_name(target) or name_from_path(path_text)
    if name is None:
        return None, unnamed_issue(context.path, line.number, target)
    info = UrlInfo(["local"], path_text, "", name)
    return make_evidence(name, "", editable, line, context, info=info), None


def env_var_target(
    target: str, editable: bool, line: LogicalLine, context: Context
) -> tuple[Evidence | None, Issue | None]:
    """A line using ${VAR}: the value is only known when pip runs, so the version is unknown."""
    name = egg_name(target)
    if name is None and not URL_START.match(target):
        match = LEADING_NAME.match(target)
        name = match.group(0) if match else None
    if name is None:
        return None, Issue(
            code="UNRESOLVED_VARIABLE",
            severity="info",
            file=context.path,
            message=f"Line {line.number}: '{target}' depends on an environment variable, so the "
            "package could not be identified.",
            hint="Write the package name literally if you want it analyzed.",
        )
    info = describe_url(target) if URL_START.match(target) else UrlInfo()
    info.tags = [tag for tag in info.tags if tag == "git"] + ["env-var"]
    return make_evidence(name, "", editable, line, context, info=info), None


def make_evidence(
    name: str,
    spec: str,
    editable: bool,
    line: LogicalLine,
    context: Context,
    info: UrlInfo,
    extras: list[str] | None = None,
    marker: str = "",
) -> Evidence:
    """Build one 'declared' Evidence item with all its tags."""
    tags = list(info.tags)
    if editable:
        tags.append("editable")
    if context.constraint:
        tags.append("constraint")
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path=context.path,
        line=line.number,
        line_text=redact(line.text),
        project_id=context.project.id,
        scope=context.scope,
        source_type=SOURCE_TYPE,
        tags=tags,
        extras=extras or [],
        marker=marker,
        location=info.location,
        ref=info.ref,
    )


# --- issues -----------------------------------------------------------------------------------


def malformed_line_issue(path: str, line_number: int, content: str, error: Exception) -> Issue:
    """Issue for a line that is not a valid requirement."""
    return Issue(
        code="MALFORMED_LINE",
        severity="warning",
        file=path,
        message=f"Line {line_number}: could not read '{content}' ({error}).",
        hint="Each line should look like 'package', 'package==1.2' or 'package>=1.0,<2'.",
    )


def unnamed_issue(path: str, line_number: int, target: str) -> Issue:
    """Issue for a URL or path whose package name can't be worked out."""
    return Issue(
        code="UNNAMED_REQUIREMENT",
        severity="info",
        file=path,
        message=f"Line {line_number}: could not tell which package '{target}' installs.",
        hint="Add '#egg=<name>' or write it as '<name> @ <url>'.",
    )


def include_issue(code: str, path: str, include: Include, problem: str) -> Issue:
    """Issue for an -r / -c line that can't be followed."""
    option = "-r" if include.kind == "requirement" else "-c"
    return Issue(
        code=code,
        severity="warning",
        file=path,
        message=f"Line {include.line}: '{option} {include.target}' {problem}",
        hint="Dependencies in that file are not included in this analysis.",
    )
