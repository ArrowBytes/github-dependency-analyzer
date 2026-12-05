"""Helpers shared by the dependency-file parsers: scopes, URLs, versions, line search, issues."""

import functools
import json
import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.models import Evidence, Issue, Project

TEST_WORD = "test"  # matches test, tests, testing
DEV_WORDS = frozenset({"dev", "develop", "development", "lint", "linting", "doc", "docs"})
FULL_SHA = re.compile(r"[0-9a-f]{40}")
ARCHIVE_SUFFIXES = (".whl", ".tar.gz", ".tar.bz2", ".tgz", ".zip")
ARCHIVE_NAME = re.compile(r"^(.+?)-\d")  # 'python-dateutil-2.9.0.tar.gz' → 'python-dateutil'
EGG = re.compile(r"(?:^|&)egg=([^&\[]+)")
URL_USERINFO = re.compile(r"(://)[^/\s@]+@")  # '://user:token@'
POETRY_PART = re.compile(r"^(\^|~=|~|==|!=|<=|>=|<|>|=)?\s*(\S+)$")
YAML_KEY = re.compile(r"^(.*?):(?:\s|$)")  # 'key: value' or 'key:' → key
YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # the fast C loader when installed


def scope_from_name(name: str, default: str) -> str:
    """Scope hinted by a file or group name: 'test' words → test; dev/lint/doc(s) → dev.

    Whole words only, so 'requirements-docker.txt' is not mistaken for docs.
    """
    words = re.split(r"[^a-z0-9]+", name.lower())
    if any(word.startswith(TEST_WORD) for word in words):
        return "test"
    if any(word in DEV_WORDS for word in words):
        return "dev"
    return default


def spec_from_text(value: str) -> str | None:
    """Turn a Pipfile-style version string into a PEP 440 specifier.

    '*' or '' → '' (no constraint); '>=1,<2' → '<2,>=1'; a version without an operator means
    exactly that version, as in Pipenv: '1.2.3' → '==1.2.3', '3.*' → '==3.*';
    anything unreadable → None.
    """
    value = value.strip()
    if value in ("", "*"):
        return ""
    if value[0].isdigit():
        value = f"=={value}"
    try:
        return str(SpecifierSet(value))
    except InvalidSpecifier:
        return None


@dataclass
class UrlInfo:
    """What a URL in a dependency file points at: git repo, local path or plain download."""

    tags: list[str] = field(default_factory=list)
    location: str = ""
    ref: str = ""
    name_guess: str | None = None


def describe_url(url: str) -> UrlInfo:
    """Classify a dependency URL; passwords/tokens in it are never kept."""
    egg = egg_name(url)
    if url.startswith("git+") or url.startswith("git@"):
        return describe_git_url(url, egg)
    if url.startswith("file:"):
        path = url.removeprefix("file://").removeprefix("file:")
        return UrlInfo(["local"], path, "", egg or name_from_path(path))
    location = strip_password(url.split("#", 1)[0])
    return UrlInfo(["url"], location, "", egg or archive_name(location))


def describe_git_url(url: str, egg: str | None) -> UrlInfo:
    """git+https://host/org/repo.git@ref#egg=name → tags, cleaned URL, ref and a name guess."""
    without_fragment = url.split("#", 1)[0].removeprefix("git+")
    if "://" in without_fragment:
        scheme, rest = without_fragment.split("://", 1)
        host, _, path = rest.partition("/")
        prefix = f"{scheme}://{host.rsplit('@', 1)[-1]}/"
    else:  # scp-like 'git@github.com:org/repo.git@ref'
        host, _, path = without_fragment.partition(":")
        prefix = f"{host.rsplit('@', 1)[-1]}:"
    path, _, ref = path.partition("@")
    kind = "git-commit" if FULL_SHA.fullmatch(ref.lower()) else "git-branch"
    repo_name = path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    return UrlInfo(["git", kind], prefix + path, ref, egg or repo_name or None)


def git_info(url: str, ref: str) -> UrlInfo:
    """Like describe_git_url, for formats that give the ref separately (Pipfile 'git' + 'ref')."""
    info = describe_git_url(url if url.startswith("git") else f"git+{url}", None)
    if ref:
        info.ref = ref
        info.tags = ["git", "git-commit" if FULL_SHA.fullmatch(ref.lower()) else "git-branch"]
    return info


def egg_name(url: str) -> str | None:
    """The '#egg=name' part of a URL (extras removed), if any."""
    if "#" not in url:
        return None
    match = EGG.search(url.split("#", 1)[1])
    return match.group(1).strip() if match else None


def name_from_path(path: str) -> str | None:
    """Guess a package name from a folder or archive path ('libs/my-lib', 'pkg-1.0.whl')."""
    last = path.rstrip("/").rsplit("/", 1)[-1]
    if last in ("", ".", ".."):
        return None
    if last.lower().endswith(ARCHIVE_SUFFIXES):
        return archive_name(last)
    return last


def archive_name(path: str) -> str | None:
    """Package name from an archive file name ('pkg-1.0.tar.gz' → 'pkg'); None if not one."""
    last = path.rsplit("/", 1)[-1]
    if not last.lower().endswith(ARCHIVE_SUFFIXES):
        return None
    match = ARCHIVE_NAME.match(last)
    return match.group(1) if match else None


def strip_password(url: str) -> str:
    """Remove 'user:token@' from a URL so secrets never reach the output."""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    host, slash, path = rest.partition("/")
    return f"{scheme}://{host.rsplit('@', 1)[-1]}{slash}{path}"


def redact(text: str) -> str:
    """Remove 'user:token@' from every URL in a line of text before it is stored."""
    return URL_USERINFO.sub(r"\1", text)


def find_line(text: str, key: str, section: str | None = None) -> int:
    """Best-effort line number of `key = ...` / `"key": ...` (after `section`, if given).

    TOML and JSON parsers don't report line numbers, so we search the text. Falls back to the
    section's line, or 1.
    """
    lines = text.splitlines()
    start = section_start(lines, section)
    pattern = re.compile(rf"""^\s*["']?{re.escape(key)}["']?\s*[=:]""", re.IGNORECASE)
    for index in range(start, len(lines)):
        if pattern.match(lines[index]):
            return index + 1
    return max(start, 1)


def section_start(lines: list[str], section: str | None) -> int:
    """Index of the line after the first line containing `section` (0 if none given/found)."""
    if section is not None:
        for index, line in enumerate(lines):
            if section in line:
                return index + 1
    return 0


def find_entry_line(text: str, needle: str, header: str, key: str) -> int:
    """Best-effort line of a list entry: search for `needle` from `key`'s line under `header`.

    Used for entries such as `"requests>=2.31",` in TOML or setup.cfg lists, which have no key
    of their own. Falls back to the key's line.
    """
    lines = text.splitlines()
    key_line = find_line(text, key, header)
    for index in range(max(key_line - 1, section_start(lines, header)), len(lines)):
        if needle in lines[index]:
            return index + 1
    return key_line


def requirement_evidence(
    text: str,
    path: str,
    line: int,
    line_text: str,
    project: Project,
    scope: str,
    source_type: str,
) -> tuple[Evidence | None, Issue | None]:
    """A PEP 508 string such as 'requests[socks]>=2.0' → one declared Evidence (or an Issue)."""
    try:
        requirement = Requirement(text)
    except InvalidRequirement as error:
        return None, malformed_requirement_issue(path, line, text, error)
    info = describe_url(requirement.url) if requirement.url else UrlInfo()
    return Evidence(
        kind="declared",
        raw_name=requirement.name,
        version_spec=str(requirement.specifier),
        file_path=path,
        line=line,
        line_text=redact(line_text),
        project_id=project.id,
        scope=scope,
        source_type=source_type,
        tags=list(info.tags),
        extras=sorted(requirement.extras),
        marker=str(requirement.marker) if requirement.marker else "",
        location=info.location,
        ref=info.ref,
    ), None


def poetry_spec(value: str) -> str | None:
    """Turn a Poetry version constraint into a PEP 440 specifier (owner decision 3).

    '*' → ''; '^1.2.3' → '>=1.2.3,<2.0.0'; '^0.2' → '>=0.2,<0.3'; '~1.2' → '>=1.2,<1.3';
    '1.2.3' → '==1.2.3'; '>=1, <2' stays a range. Returns None when it can't be converted
    (e.g. '||', which PEP 440 cannot express).
    """
    value = value.strip()
    if value in ("", "*"):
        return ""
    if "||" in value:
        return None
    parts: list[str] = []
    for part in value.split(","):
        match = POETRY_PART.match(part.strip())
        if match is None:
            return None
        operator, version = match.group(1) or "", match.group(2)
        if operator == "^":
            parts.extend(caret_range(version))
        elif operator == "~":
            parts.extend(tilde_range(version))
        else:
            parts.append(f"{'==' if operator in ('', '=') else operator}{version}")
    try:
        return str(SpecifierSet(",".join(parts)))
    except InvalidSpecifier:
        return None


def caret_range(version: str) -> list[str]:
    """'^1.2.3' → ['>=1.2.3', '<2.0.0']: allow changes that don't touch the first non-zero part."""
    numbers = version_numbers(version)
    if numbers is None:
        return [f"^{version}"]  # left invalid on purpose: SpecifierSet rejects it
    position = next((i for i, number in enumerate(numbers) if number != 0), len(numbers) - 1)
    return [f">={version}", f"<{bump(numbers, position)}"]


def tilde_range(version: str) -> list[str]:
    """'~1.2.3' → ['>=1.2.3', '<1.3.0']; '~1' → ['>=1', '<2']."""
    numbers = version_numbers(version)
    if numbers is None:
        return [f"~{version}"]
    return [f">={version}", f"<{bump(numbers, min(1, len(numbers) - 1))}"]


def version_numbers(version: str) -> list[int] | None:
    """'1.2.3' → [1, 2, 3]; None if it is not plain dotted numbers."""
    pieces = version.split(".")
    if not all(piece.isdigit() for piece in pieces):
        return None
    return [int(piece) for piece in pieces]


def bump(numbers: list[int], position: int) -> str:
    """Add 1 at position and zero everything after it: ([1, 2, 3], 1) → '1.3.0'."""
    bumped = numbers[:position] + [numbers[position] + 1] + [0] * (len(numbers) - position - 1)
    return ".".join(str(number) for number in bumped)


def malformed_entry_issue(path: str, name: str, problem: str, hint: str) -> Issue:
    """Issue for one table entry (Pipfile, Poetry) that can't be read."""
    return Issue(
        code="MALFORMED_ENTRY",
        severity="warning",
        file=path,
        message=f"Entry '{name}' could not be read: {problem}.",
        hint=hint,
    )


def malformed_requirement_issue(path: str, line: int, text: str, error: Exception) -> Issue:
    """Issue for one requirement string that is not valid PEP 508."""
    return Issue(
        code="MALFORMED_LINE",
        severity="warning",
        file=path,
        message=f"Line {line}: could not read '{text}' ({error}).",
        hint="Each entry should look like 'package', 'package==1.2' or 'package>=1.0,<2'.",
    )


def malformed_file_issue(path: str, detail: str) -> Issue:
    """Issue for a whole file that could not be read (bad TOML/JSON/Python syntax)."""
    return Issue(
        code="MALFORMED_FILE",
        severity="warning",
        file=path,
        message=f"{path} could not be read: {detail}",
        hint="Fix the file's syntax; the rest of the analysis continues without it.",
    )


def read_json_object(path: str, text: str) -> tuple[dict[str, Any], Issue | None]:
    """Parse a JSON file whose top level must be an object; ({}, MALFORMED_FILE issue) if not."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        return {}, malformed_file_issue(path, str(error))
    if not isinstance(data, dict):
        return {}, malformed_file_issue(path, "expected a JSON object at the top")
    return data, None


@functools.lru_cache(maxsize=8)
def load_yaml(text: str) -> Any:
    """Parse YAML safely (no code runs) with the fast loader; raises yaml.YAMLError.

    Cached, because a lockfile shared by a workspace is parsed once per member: the second
    member gets the same (read-only) data without parsing the text again.
    """
    return yaml.load(text, Loader=YAML_LOADER)  # a safe loader: builds plain data only


class YamlLines:
    """Line numbers of the keys in a YAML file, found by following the indentation.

    YAML parsers don't report line numbers, so one pass over the text records the line of every
    'key:' under its path, e.g. ('importers', 'packages/web', 'dependencies', 'react') → 12.
    The first occurrence of a path wins. Quoted keys are unquoted; list items are skipped.
    """

    def __init__(self, text: str, first_line: int = 1) -> None:
        """Index every key line once, starting at first_line (to read one YAML document of
        several); line numbers always count from the top of the whole text."""
        self.lines = text.splitlines()
        self.paths: dict[tuple[str, ...], int] = {}
        stack: list[tuple[int, str]] = []  # (indent, key) of the open parents
        for index, line in enumerate(self.lines):
            if index + 1 < first_line:
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "- ")):
                continue
            key = yaml_key(stripped)
            if key is None:
                continue
            indent = len(line) - len(line.lstrip(" "))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, key))
            self.paths.setdefault(tuple(item[1] for item in stack), index + 1)

    def line_of(self, *path: str) -> int:
        """1-based line of the deepest part of path that exists (1 if none does)."""
        for end in range(len(path), 0, -1):
            if path[:end] in self.paths:
                return self.paths[path[:end]]
        return 1

    def text_of(self, line: int) -> str:
        """The stripped text of a 1-based line."""
        return self.lines[line - 1].strip() if 0 < line <= len(self.lines) else ""


@functools.lru_cache(maxsize=8)
def yaml_lines(text: str, first_line: int = 1) -> YamlLines:
    """A cached YamlLines, so a lockfile shared by a workspace is indexed only once."""
    return YamlLines(text, first_line)


def yaml_key(stripped: str) -> str | None:
    """The key of a stripped YAML line: '"a@1, a@2": ...' → 'a@1, a@2'; None if no key."""
    if stripped[0] in "\"'":
        end = stripped.find(stripped[0], 1)
        if end > 0 and stripped[end + 1 : end + 2] == ":":
            return stripped[1:end]
        return None
    match = YAML_KEY.match(stripped)
    return match.group(1).strip() if match else None
