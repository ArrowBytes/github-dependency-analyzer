"""Parser for yarn.lock (spec 5.6), both formats yarn has used.

- yarn v1 has its own text format. An entry starts with a header line at the left margin that
  lists every "name@range" the entry satisfies, then indented fields:

      "lodash@^4.17.0", lodash@^4.17.21:
        version "4.17.21"
        resolved "https://registry.yarnpkg.com/lodash/-/lodash-4.17.21.tgz"

  It is read line by line, remembering which entry we are in (a small "state machine").
- yarn Berry (v2+) is YAML with the same idea: keys such as "react@npm:^18.2.0, react@npm:^18.3.0"
  and a "version" field. Berry writes "npm:" before plain ranges, which is removed so the range
  can be compared with package.json. "patch:" entries (yarn's patched copies) are skipped.

yarn.lock does not record which project asked for what, so one 'resolved' Evidence is emitted
per (name, requested range). The reconciler picks the entry whose range matches the project's
package.json; every other name only counts as transitive.
"""

import posixpath
import re
from dataclasses import dataclass, field

import yaml

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers import npm_spec
from analyzer.parsers.common import (
    FULL_SHA,
    UrlInfo,
    load_yaml,
    malformed_file_issue,
    redact,
    yaml_lines,
)

SOURCE_TYPE = "yarn-lock"
BERRY_MARKER = re.compile(r"^__metadata:", re.MULTILINE)
COMMIT_IN_URL = re.compile(r"(?:#|commit=|/)([0-9a-f]{40})(?:$|[&#/])", re.IGNORECASE)


@dataclass
class V1Entry:
    """One yarn v1 entry: its header line, the name@range keys and its fields."""

    line: int
    header: str
    keys: list[str]
    fields: dict[str, str] = field(default_factory=dict)


def parse_yarn_lock(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read yarn.lock (v1 or Berry) for one project."""
    if BERRY_MARKER.search(text):
        return parse_berry(path, text, project)
    return parse_v1(path, text, project)


# --- yarn v1 ----------------------------------------------------------------------------------


def parse_v1(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read the yarn v1 text format with a line-by-line state machine."""
    entries, issues = read_v1_entries(path, text)
    evidence: list[Evidence] = []
    for entry in entries:
        if "version" not in entry.fields:
            issues.append(line_issue(path, entry.line, entry.header, "the entry has no version"))
            continue
        for key in entry.keys:
            name, requested = split_key(key)
            evidence.append(
                lock_evidence(
                    name,
                    requested,
                    entry.fields["version"],
                    entry.fields.get("resolved", ""),
                    path,
                    entry.line,
                    entry.header,
                    project,
                )
            )
    return evidence, issues


def read_v1_entries(path: str, text: str) -> tuple[list[V1Entry], list[Issue]]:
    """Group the lines into entries.

    States: outside any entry, or inside one. A line at the left margin ending in ':' starts an
    entry; a line indented by 2 spaces is one of its fields ('version "1.2.3"'); deeper lines
    (the entry's own dependencies) are skipped. Anything else is a MALFORMED_LINE issue.
    """
    entries: list[V1Entry] = []
    issues: list[Issue] = []
    current: V1Entry | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            current = None
            if not stripped.endswith(":"):
                issues.append(line_issue(path, number, stripped, "expected 'name@range:'"))
                continue
            keys = [key.strip().strip('"') for key in stripped[:-1].split(",")]
            current = V1Entry(number, stripped, [key for key in keys if key])
            entries.append(current)
        elif current is not None and indent == 2 and " " in stripped:
            name, value = stripped.split(" ", 1)
            current.fields[name] = value.strip().strip('"')
    return entries, issues


# --- yarn Berry -------------------------------------------------------------------------------


def parse_berry(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read a yarn Berry (v2+) lockfile, which is YAML."""
    try:
        data = load_yaml(text)
    except yaml.YAMLError as error:
        return [], [malformed_file_issue(path, str(error).splitlines()[0])]
    lines = yaml_lines(text)  # a '__metadata:' line at the margin makes data a mapping
    evidence: list[Evidence] = []
    for header, entry in data.items():
        if header == "__metadata" or not isinstance(entry, dict):
            continue
        keys = [split_key(key.strip()) for key in str(header).split(",")]
        if any(is_project_itself(requested, path, project) for _, requested in keys):
            continue  # the project's own entry, under all its names
        line = lines.line_of(str(header))
        for name, requested in keys:
            if requested.startswith("patch:"):
                continue
            resolution = str(entry.get("resolution", ""))
            evidence.append(
                lock_evidence(
                    name,
                    berry_range(requested),
                    str(entry.get("version", "")),
                    split_key(resolution)[1],
                    path,
                    line,
                    lines.text_of(line),
                    project,
                )
            )
    return evidence, []


def berry_range(requested: str) -> str:
    """Berry's 'npm:^18.2.0' → '^18.2.0'; an alias 'npm:react@^18' stays as it is.

    Berry writes git sources as 'https://github.com/u/r.git#commit=<sha>'; they get a 'git+'
    prefix so they are read as git, not as a download URL.
    """
    rest = requested.removeprefix("npm:")
    if requested.startswith("npm:") and "@" not in rest[1:]:
        return rest
    if requested.startswith(("http://", "https://")) and (
        ".git#" in requested or requested.endswith(".git")
    ):
        return f"git+{requested}"
    return requested


def is_project_itself(requested: str, lock_path: str, project: Project) -> bool:
    """True for the Berry entry 'name@workspace:<folder>' of the project being analyzed."""
    if not requested.startswith("workspace:"):
        return False
    folder = requested.removeprefix("workspace:")
    lock_folder = posixpath.dirname(lock_path) or "."
    return posixpath.normpath(posixpath.join(lock_folder, folder)) == project.path


# --- shared -----------------------------------------------------------------------------------


def split_key(key: str) -> tuple[str, str]:
    """'@babel/core@^7.0.0' → ('@babel/core', '^7.0.0'); the '@' at position 0 is the scope."""
    at = key.find("@", 1)
    if at < 0:
        return key, ""
    return key[:at], key[at + 1 :]


def lock_evidence(
    name: str,
    requested: str,
    version: str,
    resolved: str,
    path: str,
    line: int,
    line_text: str,
    project: Project,
) -> Evidence:
    """One 'resolved' Evidence for a name@range key of a yarn.lock entry."""
    info = npm_spec.classify(requested)
    source = source_info(info, resolved)
    local = {"local", "workspace"} & set(source.tags)
    exact = None if local else npm_spec.exact_version(version)  # '0.0.0-use.local' is no version
    return Evidence(
        kind="resolved",
        raw_name=info.real_name or name,
        version_spec=exact or "",
        file_path=path,
        line=line,
        line_text=redact(line_text),
        project_id=project.id,
        scope="",  # yarn.lock does not record scopes
        source_type=SOURCE_TYPE,
        tags=["lock-entry", *source.tags],
        location=source.location,
        ref=source.ref,
        alias=name if info.real_name else "",
        requested=requested,
    )


def source_info(info: npm_spec.SpecInfo, resolved: str) -> UrlInfo:
    """Where the installed copy came from: git (commit from the resolved URL), local, workspace."""
    if info.kind == npm_spec.GIT:
        match = COMMIT_IN_URL.search(resolved)
        ref = match.group(1) if match else info.ref
        kind = "git-commit" if FULL_SHA.fullmatch(ref.lower()) else "git-branch"
        return UrlInfo(["git", kind], info.location, ref)
    if info.kind in (npm_spec.LOCAL, npm_spec.WORKSPACE):
        return UrlInfo(list(info.tags), info.location)
    return UrlInfo()


def line_issue(path: str, line: int, text: str, problem: str) -> Issue:
    """MALFORMED_LINE for a yarn v1 line that can't be read."""
    return Issue(
        code="MALFORMED_LINE",
        severity="warning",
        file=path,
        message=f"Line {line}: could not read '{redact(text)}' ({problem}).",
        hint="yarn.lock is written by yarn; running 'yarn install' again usually repairs it.",
    )
