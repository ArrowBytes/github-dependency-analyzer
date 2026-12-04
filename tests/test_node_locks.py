"""Tests for the npm lockfile parser (package-lock.json / npm-shrinkwrap.json, v1 and v2/v3)."""

import json
from pathlib import Path

import pytest

from analyzer.models import Evidence, Project
from analyzer.parsers.node_locks import importer_path, parse_npm_lock, search_folders

FIXTURES = Path(__file__).parent / "fixtures" / "node"
ROOT = Project(id="node:.", path=".", ecosystem="node")
WEB = Project(id="node:packages/web", path="packages/web", ecosystem="node")
SHA = "0123456789abcdef0123456789abcdef01234567"


def parse_fixture(name: str, project: Project = ROOT) -> tuple[list[Evidence], list]:
    """Parse one sample lockfile for a project, as if it sat at the repo root."""
    return parse_npm_lock("package-lock.json", (FIXTURES / name).read_text(), project)


def summary(evidence: list[Evidence]) -> list[tuple[str, str, str, str]]:
    """(name, version, scope, requested range) of each lock entry."""
    return [(e.raw_name, e.version_spec, e.scope, e.requested) for e in evidence]


def test_v3_root_project_sees_root_node_modules_only() -> None:
    """Nested node_modules (a dependency's own copy) are not visible to the root project."""
    evidence, issues = parse_fixture("package-lock-v3.json")
    assert issues == []
    assert summary(evidence) == [
        ("forked", "1.0.0", "runtime", f"github:someone/forked#{SHA}"),
        ("jest", "29.7.0", "dev", "^29.7.0"),
        ("lodash", "4.17.21", "runtime", ""),
        ("loose-envify", "1.4.0", "runtime", ""),
        ("dayjs", "1.11.13", "runtime", "npm:dayjs@^1.11.0"),
        ("react", "18.3.1", "runtime", "^18.2.0"),
        ("web", "", "runtime", ""),
    ]
    assert all(e.kind == "resolved" and e.source_type == "npm-lock" for e in evidence)
    assert all(e.tags[0] == "lock-entry" for e in evidence)


def test_v3_workspace_member_prefers_its_own_node_modules() -> None:
    """packages/web has its own lodash 3; the rest comes from the root; no link to itself."""
    evidence, _ = parse_fixture("package-lock-v3.json", WEB)
    assert summary(evidence) == [
        ("forked", "1.0.0", "runtime", ""),
        ("jest", "29.7.0", "dev", ""),
        ("loose-envify", "1.4.0", "runtime", ""),
        ("dayjs", "1.11.13", "runtime", ""),
        ("react", "18.3.1", "runtime", "^18.0.0"),
        ("lodash", "3.10.1", "runtime", "^3.10.0"),
    ]
    assert all(e.project_id == "node:packages/web" for e in evidence)


def test_v3_git_alias_and_workspace_link() -> None:
    """git URL in 'resolved' → commit; 'name' marks an alias; link: true → workspace."""
    evidence, _ = parse_fixture("package-lock-v3.json")
    by_name = {e.raw_name: e for e in evidence}
    forked = by_name["forked"]
    assert (forked.tags, forked.location, forked.ref) == (
        ["lock-entry", "git", "git-commit"],
        "ssh://github.com/someone/forked.git",
        SHA,
    )
    assert by_name["dayjs"].alias == "my-dayjs"
    web = by_name["web"]
    assert (web.tags, web.location) == (["lock-entry", "workspace"], "packages/web")


def test_v3_lines_point_at_the_package_key() -> None:
    """Each entry links to its '"node_modules/<name>": {' line."""
    evidence, _ = parse_fixture("package-lock-v3.json", WEB)
    lodash = next(e for e in evidence if e.raw_name == "lodash")
    assert (lodash.line, lodash.line_text) == (58, '"packages/web/node_modules/lodash": {')


def test_v1_dependency_tree() -> None:
    """v1: the top level of 'dependencies'; git/local/alias versions; dev flags."""
    evidence, issues = parse_fixture("package-lock-v1.json")
    assert issues == []
    assert [(e.raw_name, e.version_spec, e.scope, e.tags[1:]) for e in evidence] == [
        ("accepts", "1.3.8", "runtime", []),
        ("express", "4.19.2", "runtime", []),
        ("forked", "", "runtime", ["git", "git-commit"]),
        ("local-lib", "", "runtime", ["local"]),
        ("mime-types", "2.1.35", "dev", []),
        ("dayjs", "1.11.13", "runtime", []),
        ("nodemon", "3.1.0", "dev", []),
    ]
    assert next(e for e in evidence if e.raw_name == "dayjs").alias == "my-dayjs"


def test_v1_line_is_the_top_level_copy() -> None:
    """mime-types appears nested under accepts first; the top-level line is the one we want."""
    evidence, _ = parse_fixture("package-lock-v1.json")
    mime = next(e for e in evidence if e.raw_name == "mime-types")
    assert mime.line == 27


def test_broken_lockfiles() -> None:
    """Not an object → MALFORMED_FILE; odd entries are skipped without a crash."""
    evidence, issues = parse_fixture("broken/package-lock-array.json")
    assert (evidence, [issue.code for issue in issues]) == ([], ["MALFORMED_FILE"])
    evidence, issues = parse_fixture("broken/package-lock-bad-entries.json")
    assert (summary(evidence), issues) == ([("fine", "1.0.0", "runtime", "")], [])
    evidence, issues = parse_npm_lock("package-lock.json", "{oops", ROOT)
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]


def test_empty_lockfile_gives_nothing() -> None:
    """No 'packages' and no 'dependencies' → no evidence, no issue."""
    assert parse_npm_lock("package-lock.json", '{"lockfileVersion": 3}', ROOT) == ([], [])


@pytest.mark.parametrize(
    ("flags", "scope"),
    [
        ({"dev": True}, "dev"),
        ({"peer": True}, "peer"),
        ({"optional": True}, "optional"),
        ({"devOptional": True}, "dev"),
        ({}, "runtime"),
    ],
)
def test_flag_scopes(flags: dict[str, bool], scope: str) -> None:
    """npm's flags on a non-direct entry give its scope."""
    data = {"packages": {"node_modules/x": {"version": "1.0.0", **flags}}}
    evidence, _ = parse_npm_lock("package-lock.json", json.dumps(data), ROOT)
    assert evidence[0].scope == scope


def test_importer_path_and_search_folders() -> None:
    """Where the project sits relative to the lockfile, and where Node looks for packages."""
    assert importer_path("package-lock.json", ROOT) == ""
    assert importer_path("package-lock.json", WEB) == "packages/web"
    assert importer_path("apps/package-lock.json", Project("node:apps/a", "apps/a", "node")) == "a"
    assert search_folders("packages/web") == ["packages/web", "packages", ""]
    assert search_folders("") == [""]
