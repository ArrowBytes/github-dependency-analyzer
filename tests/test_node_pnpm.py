"""Tests for the pnpm-lock.yaml parser: lockfile versions 5, 6 and 9, importers and packages."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers.node_pnpm import (
    clean_version,
    last_document,
    lockfile_major,
    package_key,
    parse_pnpm_lock,
    read_version,
)

FIXTURES = Path(__file__).parent / "fixtures" / "node"
ROOT = Project(id="node:.", path=".", ecosystem="node")
WEB = Project(id="node:packages/web", path="packages/web", ecosystem="node")
SHA = "0123456789abcdef0123456789abcdef01234567"


def parse_fixture(name: str, project: Project = ROOT) -> tuple[list[Evidence], list]:
    """Parse one sample file as pnpm-lock.yaml at the repo root."""
    return parse_pnpm_lock("pnpm-lock.yaml", (FIXTURES / name).read_text(), project)


def direct(evidence: list[Evidence]) -> list[tuple[str, str, str, str]]:
    """(name, version, scope, specifier) of the importer's entries (those with a specifier)."""
    return [(e.raw_name, e.version_spec, e.scope, e.requested) for e in evidence if e.requested]


def others(evidence: list[Evidence]) -> list[tuple[str, str, str]]:
    """(name, version, scope) of the 'packages' entries."""
    return [(e.raw_name, e.version_spec, e.scope) for e in evidence if not e.requested]


def test_v5_specifiers_peer_suffix_and_alias() -> None:
    """v5: specifiers in their own table; '_react@…' removed; '/react/18.3.1' is an alias."""
    evidence, issues = parse_fixture("pnpm-lock-v5.yaml")
    assert issues == []
    assert direct(evidence) == [
        ("react", "18.3.1", "runtime", "npm:react@^18.2.0"),
        ("react-dom", "18.3.1", "runtime", "^18.2.0"),
        ("jest", "29.7.0", "dev", "^29.7.0"),
    ]
    assert evidence[0].alias == "my-react"
    assert others(evidence) == [
        ("@jest/core", "29.7.0", "dev"),
        ("jest", "29.7.0", "dev"),
        ("loose-envify", "1.4.0", "runtime"),
        ("react-dom", "18.3.1", "runtime"),
        ("react", "18.3.1", "runtime"),
    ]
    assert all(e.kind == "resolved" and e.source_type == "pnpm-lock" for e in evidence)


def test_v6_single_project_git_local_and_optional() -> None:
    """v6 without importers: top-level sections; git commit; file: → local."""
    evidence, issues = parse_fixture("pnpm-lock-v6.yaml")
    assert issues == []
    assert direct(evidence) == [
        ("express", "4.19.2", "runtime", "^4.19.2"),
        ("forked", "", "runtime", "github:someone/forked#main"),
        ("local-lib", "", "runtime", "file:../local-lib"),
        ("fsevents", "2.3.3", "optional", "^2.3.3"),
    ]
    forked = evidence[1]
    assert (forked.tags, forked.location, forked.ref) == (
        ["lock-entry", "git", "git-commit"],
        "github.com/someone/forked",
        SHA,
    )
    assert evidence[2].tags == ["lock-entry", "local"]
    assert others(evidence) == [
        ("accepts", "1.3.8", "runtime"),
        ("express", "4.19.2", "runtime"),
        ("fsevents", "2.3.3", "optional"),
        ("forked", "1.0.0", "runtime"),  # git package: its 'name' and 'version' fields
    ]


def test_v9_workspace_member() -> None:
    """v9 importers: link → workspace; catalog: resolved; peer suffix removed; alias."""
    evidence, issues = parse_fixture("pnpm-lock-v9.yaml", WEB)
    assert issues == []
    assert direct(evidence) == [
        ("@scope/ui", "", "runtime", "workspace:*"),
        ("react", "18.3.1", "runtime", "catalog:"),
        ("react-dom", "18.3.1", "runtime", "^18.2.0"),
        ("string-width", "4.2.3", "runtime", "npm:string-width@^4.2.0"),
    ]
    ui, *_, alias = [e for e in evidence if e.requested]
    assert (ui.tags, ui.location) == (["lock-entry", "workspace"], "../ui")
    assert alias.alias == "string-width-cjs"
    assert others(evidence) == [
        ("loose-envify", "1.4.0", ""),
        ("react-dom", "18.3.1", ""),
        ("react", "18.3.1", ""),
        ("string-width", "4.2.3", ""),
        ("typescript", "5.6.3", ""),
    ]


def test_v9_lines_follow_the_importer() -> None:
    """'react' appears under two importers: each project links to its own line."""
    web, _ = parse_fixture("pnpm-lock-v9.yaml", WEB)
    ui, _ = parse_fixture("pnpm-lock-v9.yaml", Project("node:packages/ui", "packages/ui", "node"))
    assert [(e.line, e.line_text) for e in web if e.raw_name == "react" and e.requested] == [
        (26, "react:")
    ]
    assert [(e.line, e.requested) for e in ui if e.raw_name == "react" and e.requested] == [
        (38, "^18.0.0")
    ]


def test_v9_root_importer_and_unknown_member() -> None:
    """'.' is the lockfile's own folder; a project missing from importers gets packages only."""
    root, _ = parse_fixture("pnpm-lock-v9.yaml")
    assert direct(root) == [("typescript", "5.6.3", "dev", "~5.6.2")]
    stray, _ = parse_fixture("pnpm-lock-v9.yaml", Project("node:docs", "docs", "node"))
    assert direct(stray) == []
    assert len(others(stray)) == 5


def test_lockfile_in_a_subfolder() -> None:
    """tools/pnpm-lock.yaml: the member tools/cli is importer 'cli'."""
    text = "lockfileVersion: '9.0'\nimporters:\n  cli:\n    dependencies:\n      a:\n"
    text += "        specifier: ^1\n        version: 1.0.0\n"
    cli = Project(id="node:tools/cli", path="tools/cli", ecosystem="node")
    evidence, _ = parse_pnpm_lock("tools/pnpm-lock.yaml", text, cli)
    assert direct(evidence) == [("a", "1.0.0", "runtime", "^1")]
    assert evidence[0].line == 5


def test_broken_and_unknown_versions() -> None:
    """Bad YAML / not a mapping → MALFORMED_FILE; an unknown version → info issue, still read."""
    evidence, issues = parse_fixture("broken/pnpm-lock-bad.yaml")
    assert (evidence, [issue.code for issue in issues]) == ([], ["MALFORMED_FILE"])
    evidence, issues = parse_pnpm_lock("pnpm-lock.yaml", "- 1\n- 2\n", ROOT)
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]
    text = "lockfileVersion: '10.0'\nimporters:\n  .:\n    dependencies:\n      a:\n"
    text += "        specifier: ^1\n        version: 1.0.0\n"
    evidence, issues = parse_pnpm_lock("pnpm-lock.yaml", text, ROOT)
    assert direct(evidence) == [("a", "1.0.0", "runtime", "^1")]
    assert [(issue.code, issue.severity) for issue in issues] == [
        ("LOCKFILE_VERSION_UNKNOWN", "info")
    ]
    _, issues = parse_pnpm_lock("pnpm-lock.yaml", "dependencies: {}\n", ROOT)
    assert [issue.code for issue in issues] == ["LOCKFILE_VERSION_UNKNOWN"]


def test_odd_shapes_are_skipped() -> None:
    """Sections or packages that aren't mappings, and unreadable package keys, are ignored."""
    text = (
        "lockfileVersion: '6.0'\nimporters: [1]\ndependencies: [a]\n"
        "packages:\n  github.com/u/r/abc: {}\n  /a@1.0.0: just-text\n"
    )
    evidence, issues = parse_pnpm_lock("pnpm-lock.yaml", text, ROOT)
    assert issues == []
    assert others(evidence) == [("a", "1.0.0", "")]
    assert parse_pnpm_lock("pnpm-lock.yaml", "lockfileVersion: 9\npackages: [1]\n", ROOT) == (
        [],
        [],
    )


@pytest.mark.parametrize(
    ("value", "major"),
    [("9.0", 9), (5.4, 5), ("5.4-inlineSpecifiers", 5), (6, 6), (None, None), ("x", None)],
)
def test_lockfile_major(value: object, major: int | None) -> None:
    """lockfileVersion in its many spellings."""
    assert lockfile_major(value) == major


@pytest.mark.parametrize(
    ("key", "major", "expected"),
    [
        ("/react/18.2.0", 5, ("react", "18.2.0")),
        ("/@babel/core/7.22.0", 5, ("@babel/core", "7.22.0")),
        ("/react-dom/18.2.0_react@18.2.0", 5, ("react-dom", "18.2.0")),
        ("/a/b/c/d", 5, (None, "")),
        ("/react@18.2.0", 6, ("react", "18.2.0")),
        ("/@babel/core@7.22.0(supports-color@5.5.0)", 6, ("@babel/core", "7.22.0")),
        ("react@18.2.0", 9, ("react", "18.2.0")),
        ("github.com/u/r/abc", 6, (None, "")),
    ],
)
def test_package_key(key: str, major: int, expected: tuple) -> None:
    """'packages' keys of every version → (name, version)."""
    assert package_key(key, major) == expected


@pytest.mark.parametrize(
    ("version", "cleaned"),
    [
        ("18.2.0(react@18.2.0)", "18.2.0"),
        ("18.2.0_react@18.2.0", "18.2.0"),
        ("1.0.0-beta.1_x@1", "1.0.0-beta.1"),
        ("link:../ui", "link:../ui"),
    ],
)
def test_clean_version(version: str, cleaned: str) -> None:
    """Peer suffixes are removed in both spellings."""
    assert clean_version(version) == cleaned


@pytest.mark.parametrize(
    ("version", "real_name", "exact", "tags", "location", "ref"),
    [
        ("1.2.3", None, "1.2.3", [], "", ""),
        ("link:../ui", None, "", ["workspace"], "../ui", ""),
        ("file:../x", None, "", ["local"], "../x", ""),
        (f"github.com/u/r/{SHA}", None, "", ["git", "git-commit"], "github.com/u/r", SHA),
        (
            f"git+https://user:pw@gitlab.com/u/r.git#{SHA}",
            None,
            "",
            ["git", "git-commit"],
            "https://gitlab.com/u/r.git",
            SHA,
        ),
        (
            "git+https://gitlab.com/u/r.git#main",
            None,
            "",
            ["git", "git-branch"],
            "https://gitlab.com/u/r.git",
            "",
        ),
        ("/string-width@4.2.3", "string-width", "4.2.3", [], "", ""),
        ("@scope/x@1.0.0", "@scope/x", "1.0.0", [], "", ""),
        ("https://x.org/a.tgz", None, "", ["url"], "https://x.org/a.tgz", ""),
        ("", None, "", [], "", ""),
    ],
)
def test_read_version(
    version: str, real_name: str | None, exact: str, tags: list, location: str, ref: str
) -> None:
    """Every kind of importer 'version' value."""
    name, version_spec, info = read_version(version)
    assert (name, version_spec, info.tags, info.location, info.ref) == (
        real_name,
        exact,
        tags,
        location,
        ref,
    )


TWO_DOCUMENTS = """\
---
lockfileVersion: '9.0'

importers:

  .:
    packageManagerDependencies:
      pnpm:
        specifier: 10.0.0
        version: 10.0.0

packages:

  pnpm@10.0.0:
    resolution: {integrity: sha512-a}

---
lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      react:
        specifier: ^18.2.0
        version: 18.3.1

packages:

  react@18.3.1:
    resolution: {integrity: sha512-b}
"""


def test_newer_pnpm_two_documents_reads_the_last_one() -> None:
    """Newer pnpm writes a document about pnpm itself first; the project's lockfile is the last.

    Lines still count from the top of the whole file (found live on vitejs/vite).
    """
    evidence, issues = parse_pnpm_lock("pnpm-lock.yaml", TWO_DOCUMENTS, ROOT)
    assert issues == []
    assert direct(evidence) == [("react", "18.3.1", "runtime", "^18.2.0")]
    assert others(evidence) == [("react", "18.3.1", "")]  # pnpm itself is not a dependency
    assert [(e.line, e.line_text) for e in evidence] == [(24, "react:"), (30, "react@18.3.1:")]


def test_last_document() -> None:
    """No separator → the whole text; a leading '---' only → the rest, starting at line 2."""
    assert last_document("a: 1\n") == ("a: 1\n", 1)
    assert last_document("---\na: 1\n") == ("a: 1\n", 2)
