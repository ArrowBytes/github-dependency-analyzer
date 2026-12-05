"""Tests for the yarn.lock parser: yarn v1 (state machine) and yarn Berry (YAML)."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers.node_yarn import berry_range, parse_yarn_lock, split_key

FIXTURES = Path(__file__).parent / "fixtures" / "node"
ROOT = Project(id="node:.", path=".", ecosystem="node")
UI = Project(id="node:packages/ui", path="packages/ui", ecosystem="node")
SHA = "0123456789abcdef0123456789abcdef01234567"


def parse_fixture(name: str, project: Project = ROOT) -> tuple[list[Evidence], list]:
    """Parse one sample file as yarn.lock at the repo root."""
    return parse_yarn_lock("yarn.lock", (FIXTURES / name).read_text(), project)


def summary(evidence: list[Evidence]) -> list[tuple[str, str, str]]:
    """(name, version, requested range) of each entry."""
    return [(e.raw_name, e.version_spec, e.requested) for e in evidence]


def test_v1_one_clue_per_requested_range() -> None:
    """A header with two ranges gives two clues; two lodash versions both appear."""
    evidence, issues = parse_fixture("yarn-v1.lock")
    assert issues == []
    assert summary(evidence) == [
        ("@babel/code-frame", "7.22.13", "^7.0.0"),
        ("@babel/code-frame", "7.22.13", "^7.22.13"),
        ("forked", "1.0.0", "github:someone/forked#main"),
        ("local-lib", "", "file:../local-lib"),
        ("lodash", "3.10.1", "^3.10.0"),
        ("lodash", "4.17.21", "^4.17.0"),
        ("lodash", "4.17.21", "^4.17.21"),
        ("react", "18.3.1", "npm:react@^18.2.0"),
    ]
    assert all(e.kind == "resolved" and e.source_type == "yarn-lock" for e in evidence)
    assert all(e.scope == "" and e.tags[0] == "lock-entry" for e in evidence)


def test_v1_lines_sources_and_aliases() -> None:
    """Header line + text; the git commit comes from 'resolved'; local and alias entries."""
    evidence, _ = parse_fixture("yarn-v1.lock")
    by_name = {e.raw_name: e for e in evidence}
    babel = by_name["@babel/code-frame"]
    assert (babel.line, babel.line_text) == (
        5,
        '"@babel/code-frame@^7.0.0", "@babel/code-frame@^7.22.13":',
    )
    forked = by_name["forked"]
    assert (forked.tags, forked.location, forked.ref) == (
        ["lock-entry", "git", "git-commit"],
        "github:someone/forked",
        SHA,
    )
    assert (by_name["local-lib"].tags, by_name["local-lib"].location) == (
        ["lock-entry", "local"],
        "../local-lib",
    )
    assert by_name["react"].alias == "my-react"


def test_v1_bad_lines_are_issues_and_parsing_continues() -> None:
    """A header without ':' and an entry without a version → MALFORMED_LINE; react is kept."""
    evidence, issues = parse_fixture("broken/yarn-v1-bad.lock")
    assert summary(evidence) == [("react", "18.3.1", "^18.2.0")]
    assert [(issue.code, issue.message) for issue in issues] == [
        (
            "MALFORMED_LINE",
            "Line 4: could not read 'this line has no colon' (expected 'name@range:').",
        ),
        (
            "MALFORMED_LINE",
            "Line 5: could not read 'lodash@^4.17.0:' (the entry has no version).",
        ),
    ]


def test_berry_entries() -> None:
    """'npm:' removed from plain ranges; patch entries and the project's own entry skipped."""
    evidence, issues = parse_fixture("yarn-berry.lock")
    assert issues == []
    assert summary(evidence) == [
        ("@types/node", "20.14.2", "^20.0.0"),
        ("forked", "1.0.0", f"git+https://github.com/someone/forked.git#commit={SHA}"),
        ("lodash", "4.17.21", "^4.17.0"),
        ("lodash", "4.17.21", "^4.17.21"),
        ("react", "18.3.1", "npm:react@^18.2.0"),
        ("resolve", "1.22.8", "^1.22.0"),
        ("ui", "", "workspace:*"),
        ("ui", "", "workspace:packages/ui"),
    ]


def test_berry_git_and_workspace_entries() -> None:
    """Berry git URLs are git (commit from the URL); workspace entries carry no version."""
    evidence, _ = parse_fixture("yarn-berry.lock")
    forked = next(e for e in evidence if e.raw_name == "forked")
    assert (forked.tags, forked.location, forked.ref, forked.line) == (
        ["lock-entry", "git", "git-commit"],
        "https://github.com/someone/forked.git",
        SHA,
        25,
    )
    ui = [e for e in evidence if e.raw_name == "ui"]
    assert [(e.tags, e.location) for e in ui] == [
        (["lock-entry", "workspace"], "*"),
        (["lock-entry", "workspace"], "packages/ui"),
    ]


def test_berry_member_does_not_see_itself() -> None:
    """For packages/ui, its own entry (all its names) is skipped and the root is a workspace."""
    evidence, _ = parse_fixture("yarn-berry.lock", UI)
    names = [(e.raw_name, e.tags[1:]) for e in evidence]
    assert ("ui", ["workspace"]) not in names
    assert ("berry-app", ["workspace"]) in names


def test_berry_broken_yaml() -> None:
    """Bad YAML → MALFORMED_FILE; odd entries (not mappings) are skipped."""
    evidence, issues = parse_fixture("broken/yarn-berry-bad.lock")
    assert (evidence, [issue.code for issue in issues]) == ([], ["MALFORMED_FILE"])
    evidence, issues = parse_yarn_lock("yarn.lock", "__metadata:\n  version: 8\nx@1: 2\n", ROOT)
    assert (evidence, issues) == ([], [])


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("lodash@^4.17.0", ("lodash", "^4.17.0")),
        ("@babel/core@^7.0.0", ("@babel/core", "^7.0.0")),
        ("my-react@npm:react@^18", ("my-react", "npm:react@^18")),
        ("left-pad", ("left-pad", "")),
    ],
)
def test_split_key(key: str, expected: tuple[str, str]) -> None:
    """The '@' that starts a scope is not the separator."""
    assert split_key(key) == expected


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("npm:^18.2.0", "^18.2.0"),
        ("npm:react@^18", "npm:react@^18"),
        ("https://github.com/u/r.git#commit=abc", "git+https://github.com/u/r.git#commit=abc"),
        ("https://example.com/x-1.0.0.tgz", "https://example.com/x-1.0.0.tgz"),
        ("workspace:*", "workspace:*"),
    ],
)
def test_berry_range(requested: str, expected: str) -> None:
    """Berry ranges become comparable with package.json."""
    assert berry_range(requested) == expected
