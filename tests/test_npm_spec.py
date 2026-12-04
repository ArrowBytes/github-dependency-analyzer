"""Tests for npm version specs: each row of the spec 5.6 table, exact versions and range checks."""

import pytest

from analyzer.parsers.npm_spec import classify, exact_version, satisfies

SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("spec", "kind", "version_spec", "tags"),
    [
        ("^1.2.3", "range", "^1.2.3", []),
        ("~1.2", "range", "~1.2", []),
        (">=2", "range", ">=2", []),
        ("1.x", "range", "1.x", []),
        (">=1 <2", "range", ">=1 <2", []),
        ("1 || 2", "range", "1 || 2", []),
        ("1.0.0 - 2.0.0", "range", "1.0.0 - 2.0.0", []),
        ("1", "range", "1", []),
        ("1.2.3", "exact", "1.2.3", []),
        ("=v1.2.3", "exact", "1.2.3", []),
        ("1.2.3-beta.1", "exact", "1.2.3-beta.1", []),
        ("  1.2.3  ", "exact", "1.2.3", []),
        ("*", "unbounded", "", []),
        ("", "unbounded", "", []),
        ("x", "unbounded", "", []),
        ("latest", "unbounded", "", ["dist-tag"]),
        ("next", "unbounded", "", ["dist-tag"]),
        ("file:../lib", "local", "", ["local"]),
        ("link:./vendor/x", "local", "", ["local"]),
        ("workspace:*", "workspace", "", ["workspace"]),
        ("workspace:^1.0.0", "workspace", "", ["workspace"]),
        ("catalog:", "unknown", "", ["catalog"]),
        ("catalog:react18", "unknown", "", ["catalog"]),
        ("https://example.com/x-1.0.0.tgz", "unknown", "", ["url"]),
        ("^^1 !!", "invalid", "", []),
    ],
)
def test_classify_table(spec: str, kind: str, version_spec: str, tags: list[str]) -> None:
    """Every row of the spec table lands in the right kind with the right stored version."""
    info = classify(spec)
    assert (info.kind, info.version_spec, info.tags) == (kind, version_spec, tags)


@pytest.mark.parametrize(
    ("spec", "location", "ref", "tag"),
    [
        (f"github:user/repo#{SHA}", "github:user/repo", SHA, "git-commit"),
        ("github:user/repo#main", "github:user/repo", "main", "git-branch"),
        ("user/repo", "user/repo", "", "git-branch"),
        ("user/repo#v1.0.0", "user/repo", "v1.0.0", "git-branch"),
        ("gitlab:group/repo#dev", "gitlab:group/repo", "dev", "git-branch"),
        (
            f"git+https://user:token@github.com/org/repo.git#{SHA.upper()}",
            "https://github.com/org/repo.git",
            SHA.upper(),
            "git-commit",
        ),
        ("git+ssh://git@github.com/o/r.git", "ssh://github.com/o/r.git", "", "git-branch"),
        (
            "git://github.com/o/r.git#semver:^1.0",
            "git://github.com/o/r.git",
            "semver:^1.0",
            "git-branch",
        ),
    ],
)
def test_git_specs(spec: str, location: str, ref: str, tag: str) -> None:
    """Git specs: passwords removed, ref kept, only a full SHA counts as a commit."""
    info = classify(spec)
    assert info.kind == "git"
    assert (info.location, info.ref, info.tags) == (location, ref, ["git", tag])


@pytest.mark.parametrize(
    ("spec", "real_name", "kind", "version_spec"),
    [
        ("npm:react@^18.2.0", "react", "range", "^18.2.0"),
        ("npm:@scope/pkg@1.0.0", "@scope/pkg", "exact", "1.0.0"),
        ("npm:lodash", "lodash", "unbounded", ""),
    ],
)
def test_alias_uses_the_real_name(spec: str, real_name: str, kind: str, version_spec: str) -> None:
    """'npm:real@range' → the real package name, its range classified as usual, tag 'alias'."""
    info = classify(spec)
    assert (info.real_name, info.kind, info.version_spec) == (real_name, kind, version_spec)
    assert info.tags[0] == "alias"


def test_exact_version() -> None:
    """Only one exact version counts; ranges and garbage do not."""
    assert exact_version("4.17.21") == "4.17.21"
    assert exact_version("v1.0.0") == "1.0.0"
    assert exact_version("^4.17.21") is None
    assert exact_version("1.2") is None
    assert exact_version("") is None


@pytest.mark.parametrize(
    ("version", "spec", "expected"),
    [
        ("1.4.0", "^1.2.3", True),
        ("2.0.0", "^1.2.3", False),
        ("1.2.9", "~1.2", True),
        ("1.3.0", "~1.2", False),
        ("3.10.1", "1.x || 3.x", True),
        ("v18.3.1", ">=18 <19", True),
        ("1.0.0", "", True),
        ("not-a-version", "^1.0.0", None),
        ("1.0.0", "latest", None),
    ],
)
def test_satisfies(version: str, spec: str, expected: bool | None) -> None:
    """npm range checks via semantic_version (None when either side can't be read)."""
    assert satisfies(version, spec) == expected
