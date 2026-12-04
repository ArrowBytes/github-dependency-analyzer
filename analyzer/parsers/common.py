"""Helpers shared by the dependency-file parsers: scopes, URLs, versions, line search, issues."""

import re
from dataclasses import dataclass, field

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from analyzer.models import Issue

TEST_WORD = "test"  # matches test, tests, testing
DEV_WORDS = frozenset({"dev", "develop", "development", "lint", "linting", "doc", "docs"})
FULL_SHA = re.compile(r"[0-9a-f]{40}")
ARCHIVE_SUFFIXES = (".whl", ".tar.gz", ".tar.bz2", ".tgz", ".zip")
ARCHIVE_NAME = re.compile(r"^(.+?)-\d")  # 'python-dateutil-2.9.0.tar.gz' → 'python-dateutil'
EGG = re.compile(r"(?:^|&)egg=([^&\[]+)")
URL_USERINFO = re.compile(r"(://)[^/\s@]+@")  # '://user:token@'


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
    start = 0
    if section is not None:
        for index, line in enumerate(lines):
            if section in line:
                start = index + 1
                break
    pattern = re.compile(rf"""^\s*["']?{re.escape(key)}["']?\s*[=:]""", re.IGNORECASE)
    for index in range(start, len(lines)):
        if pattern.match(lines[index]):
            return index + 1
    return max(start, 1)


def malformed_file_issue(path: str, detail: str) -> Issue:
    """Issue for a whole file that could not be read (bad TOML/JSON/Python syntax)."""
    return Issue(
        code="MALFORMED_FILE",
        severity="warning",
        file=path,
        message=f"{path} could not be read: {detail}",
        hint="Fix the file's syntax; the rest of the analysis continues without it.",
    )
