"""Parser for pnpm-lock.yaml (spec 5.6), lockfile versions 5, 6 and 9.

pnpm records each project's direct dependencies under "importers" ('.' is the lockfile's own
folder, 'packages/web' a workspace member). A single-project v5/v6 file keeps them at the top
level instead. The shapes differ by version:

- v6 / v9:  react: {specifier: ^18.2.0, version: 18.2.0(react-dom@18.2.0)}
- v5:       specifiers: {react: ^18.2.0}  +  dependencies: {react: 18.2.0_react-dom@18.2.0}

Newer pnpm versions write two YAML documents (separated by '---'): first a small one about
pnpm itself ('packageManagerDependencies'), then the project's lockfile. The last document is
the one read.

The '(…)' or '_…' tail names the peer packages a copy was installed with; it is removed.
'link:../ui' points at another workspace package. The "packages" section lists every installed
package (keys '/react/18.2.0' in v5, '/react@18.2.0' in v6, 'react@18.2.0' in v9); those names
are emitted too, without a requested range, so the reconciler can count them as transitive.
"""

import posixpath
import re
from typing import Any

import yaml

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers import npm_spec
from analyzer.parsers.common import (
    FULL_SHA,
    UrlInfo,
    YamlLines,
    load_yaml,
    malformed_file_issue,
    redact,
    strip_password,
    yaml_lines,
)

SOURCE_TYPE = "pnpm-lock"
SECTIONS = {"dependencies": "runtime", "devDependencies": "dev", "optionalDependencies": "optional"}
V5_PEERS = re.compile(r"^(\d+\.\d+\.\d+[^_]*)_.+$")  # '18.2.0_react@18.2.0' → '18.2.0'
ALIAS_VERSION = re.compile(r"^/?((?:@[^/@]+/)?[^/@]+)[@/](\d+\.\d+\.\d+\S*)$")  # '/name@1.2.3'
LEADING_NUMBER = re.compile(r"^\d+(?:\.\d+)?")


def parse_pnpm_lock(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read pnpm-lock.yaml for one project: its direct dependencies, then every other package."""
    document, first_line = last_document(text)
    try:
        data = load_yaml(document)
    except yaml.YAMLError as error:
        return [], [malformed_file_issue(path, str(error).splitlines()[0])]
    if not isinstance(data, dict):
        return [], [malformed_file_issue(path, "expected a YAML mapping at the top")]
    major = lockfile_major(data.get("lockfileVersion"))
    issues = [] if major is not None and 5 <= major <= 9 else [unknown_version_issue(path, data)]
    lines = yaml_lines(text, first_line)
    importer, base = find_importer(data, path, project)
    evidence = importer_evidence(importer, base, path, lines, project)
    evidence.extend(packages_evidence(data, major or 9, path, lines, project))
    return evidence, issues


def last_document(text: str) -> tuple[str, int]:
    """The text after the last '---' line, and the 1-based line where it starts."""
    lines = text.splitlines(keepends=True)
    markers = [index for index, line in enumerate(lines) if line.rstrip() == "---"]
    if not markers:
        return text, 1
    return "".join(lines[markers[-1] + 1 :]), markers[-1] + 2


def lockfile_major(value: Any) -> int | None:
    """'9.0' → 9, 5.4 → 5, '5.4-inlineSpecifiers' → 5; None if there is no version."""
    match = LEADING_NUMBER.match(str(value)) if value is not None else None
    return int(float(match.group(0))) if match else None


def find_importer(
    data: dict[str, Any], path: str, project: Project
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The project's entry and its YAML path: importers.<folder>, or the top level."""
    importers = data.get("importers")
    if not isinstance(importers, dict):
        return data, ()
    folder = posixpath.relpath(project.path, posixpath.dirname(path) or ".")
    entry = importers.get(folder)
    return (entry if isinstance(entry, dict) else {}), ("importers", folder)


def importer_evidence(
    importer: dict[str, Any],
    base: tuple[str, ...],
    path: str,
    lines: YamlLines,
    project: Project,
) -> list[Evidence]:
    """The project's direct dependencies, with the range it asked for ('specifier')."""
    specifiers = importer.get("specifiers")  # v5 keeps them in their own table
    specifiers = specifiers if isinstance(specifiers, dict) else {}
    evidence: list[Evidence] = []
    for section, scope in SECTIONS.items():
        table = importer.get(section)
        if not isinstance(table, dict):
            continue
        for name, value in table.items():
            if isinstance(value, dict):  # v6 / v9
                specifier, version = value.get("specifier", ""), value.get("version", "")
            else:  # v5
                specifier, version = specifiers.get(name, ""), value
            line = lines.line_of(*base, section, str(name))
            evidence.append(
                lock_evidence(
                    str(name), str(version), str(specifier), scope, path, line, lines, project
                )
            )
    return evidence


def packages_evidence(
    data: dict[str, Any], major: int, path: str, lines: YamlLines, project: Project
) -> list[Evidence]:
    """One Evidence per entry of the 'packages' section (counted as transitive unless declared)."""
    packages = data.get("packages")
    if not isinstance(packages, dict):
        return []
    evidence: list[Evidence] = []
    for key, entry in packages.items():
        entry = entry if isinstance(entry, dict) else {}
        name, version = package_key(str(key), major)
        if isinstance(entry.get("name"), str):  # git and tarball packages name themselves
            name, version = entry["name"], str(entry.get("version", version))
        if name is None:
            continue
        line = lines.line_of("packages", str(key))
        evidence.append(
            lock_evidence(name, version, "", package_scope(entry), path, line, lines, project)
        )
    return evidence


def package_key(key: str, major: int) -> tuple[str | None, str]:
    """'/react/18.2.0' (v5), '/react@18.2.0' (v6), 'react@18.2.0(x@1)' (v9) → ('react', '18.2.0').

    Keys that are not 'name + version' (e.g. 'github.com/user/repo/<sha>') → (None, '').
    """
    bare = key.lstrip("/").split("(", 1)[0]
    if major >= 6:
        at = bare.find("@", 1)
        if at < 0:
            return None, ""
        return bare[:at], clean_version(bare[at + 1 :])
    parts = bare.split("/")
    size = 3 if bare.startswith("@") else 2
    if len(parts) != size:
        return None, ""
    return "/".join(parts[:-1]), clean_version(parts[-1])


def package_scope(entry: dict[str, Any]) -> str:
    """v5/v6 mark entries 'dev: true/false' and 'optional: true'; v9 records no scope."""
    if entry.get("dev") is True:
        return "dev"
    if entry.get("optional") is True:
        return "optional"
    if entry.get("dev") is False:
        return "runtime"
    return ""


def clean_version(version: str) -> str:
    """Remove the peer tail: '1.2.3(react@18.2.0)' and '1.2.3_react@18.2.0' → '1.2.3'."""
    version = version.split("(", 1)[0]
    match = V5_PEERS.match(version)
    return match.group(1) if match else version


def lock_evidence(
    name: str,
    version: str,
    specifier: str,
    scope: str,
    path: str,
    line: int,
    lines: YamlLines,
    project: Project,
) -> Evidence:
    """One 'resolved' Evidence for a pnpm-lock.yaml entry."""
    real_name, exact, info = read_version(clean_version(version))
    return Evidence(
        kind="resolved",
        raw_name=real_name or name,
        version_spec=exact,
        file_path=path,
        line=line,
        line_text=redact(lines.text_of(line)),
        project_id=project.id,
        scope=scope,
        source_type=SOURCE_TYPE,
        tags=["lock-entry", *info.tags],
        location=info.location,
        ref=info.ref,
        alias=name if real_name and real_name != name else "",
        requested=specifier,
    )


def read_version(version: str) -> tuple[str | None, str, UrlInfo]:
    """What an importer 'version' says: (real name if an alias, exact version, source).

    '18.2.0' → exact; 'link:../ui' → workspace; 'file:../x' → local; a git URL or
    'github.com/u/r/<sha>' → git; '/string-width@4.2.3' or 'string-width@4.2.3' → an alias.
    """
    if version.startswith("link:"):
        return None, "", UrlInfo(["workspace"], version.removeprefix("link:"))
    if version.startswith("file:"):
        return None, "", UrlInfo(["local"], version.removeprefix("file:"))
    exact = npm_spec.exact_version(version)
    if exact is not None:
        return None, exact, UrlInfo()
    if version.startswith(npm_spec.GIT_PREFIXES) or "github.com/" in version:
        return None, "", git_info(version)
    alias = ALIAS_VERSION.match(version)
    if alias is not None:
        return alias.group(1), alias.group(2), UrlInfo()
    return None, "", UrlInfo(["url"], strip_password(version)) if version else UrlInfo()


def git_info(version: str) -> UrlInfo:
    """A git source; the ref is a commit when the text holds a full 40-character SHA."""
    sha = next((part for part in re.split(r"[/#=]", version) if FULL_SHA.fullmatch(part)), "")
    location = strip_password(version.split("#", 1)[0].removeprefix("git+"))
    if sha and location.endswith(f"/{sha}"):
        location = location.removesuffix(f"/{sha}")
    return UrlInfo(["git", "git-commit" if sha else "git-branch"], location, sha)


def unknown_version_issue(path: str, data: dict[str, Any]) -> Issue:
    """Info issue: a lockfile version this parser was not written for (read as best it can)."""
    return Issue(
        code="LOCKFILE_VERSION_UNKNOWN",
        severity="info",
        file=path,
        message=(
            f"{path} has lockfileVersion {data.get('lockfileVersion')!r}; versions 5 to 9 are "
            "known, so it was read on a best-effort basis."
        ),
        hint="Results for this lockfile may be incomplete.",
    )
