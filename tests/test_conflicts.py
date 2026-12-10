"""Tests for the conflict check (spec 5.10): one case per rule, Python, Node and images."""

import pytest

from analyzer.conflicts import find_conflicts
from analyzer.models import Evidence


def clue(
    spec: str,
    *,
    kind: str = "declared",
    file: str = "requirements.txt",
    line: int = 1,
    tags: list[str] | None = None,
    marker: str = "",
    requested: str = "",
    ref: str = "",
) -> Evidence:
    """One version clue for package 'pkg'."""
    return Evidence(
        kind=kind,
        raw_name="pkg",
        version_spec=spec,
        file_path=file,
        line=line,
        line_text="",
        project_id="python:.",
        scope="runtime",
        tags=tags or [],
        marker=marker,
        requested=requested,
        ref=ref,
    )


def lock(spec: str, file: str = "poetry.lock", requested: str = "") -> Evidence:
    """A lockfile entry."""
    return clue(spec, kind="resolved", file=file, tags=["lock-entry"], requested=requested)


def npm(spec: str, file: str = "package.json") -> Evidence:
    """A package.json declaration: 'requested' is the spec as written."""
    return clue(spec, file=file, requested=spec)


PY_CASES = [
    # (description, items, conflict expected?)
    ("two pins differ", [clue("==1.0"), clue("==2.0", file="dev.txt")], True),
    ("1.0 and 1.0.0 are one version", [clue("==1.0"), clue("==1.0.0", file="dev.txt")], False),
    ("lockfile differs from a pin", [clue("==1.0"), lock("==1.1")], True),
    ("lockfile outside the range", [clue(">=1,<2"), lock("==2.1")], True),
    ("lockfile inside the range", [clue(">=1,<2"), lock("==1.9")], False),
    ("pin outside another file's range", [clue("~=1.4"), clue("==2.0", file="dev.txt")], True),
    ("pre-release inside the range", [clue(">=1"), lock("==2.0b1")], False),
    ("constraint pin outside the range", [clue(">=2"), clue("==1.5", tags=["constraint"])], True),
    ("two ranges are never compared", [clue("<2"), clue(">=3", file="dev.txt")], False),
    ("'==1.*' is a range", [clue("==1.*"), lock("==1.4")], False),
    ("'==1.*' does not fit 2.0", [clue("==1.*"), lock("==2.0")], True),
    ("unreadable spec is skipped", [clue("==1.0"), clue("not a spec", file="dev.txt")], False),
    ("git dependency is skipped", [clue("==1.0"), clue("==2.0", tags=["git"])], False),
    ("local path is skipped", [clue("==1.0"), clue("==2.0", tags=["local"])], False),
    ("environment variable is skipped", [clue("==1.0"), clue("==2.0", tags=["env-var"])], False),
    ("an import is not a version clue", [clue("==1.0"), clue("==2.0", kind="observed")], False),
    ("one pin alone", [clue("==1.0")], False),
    (
        "different markers are not compared",
        [
            clue("==1.0", marker='python_version < "3.8"'),
            clue("==2.0", marker='python_version >= "3.8"'),
        ],
        False,
    ),
    (
        "the same marker is compared",
        [
            clue("==1.0", marker="sys_platform == 'win32'"),
            clue("==2.0", marker="sys_platform == 'win32'"),
        ],
        True,
    ),
    (
        "a lockfile is compared only with unmarked declarations",
        [clue("==1.0", marker='python_version < "3.8"'), lock("==2.0")],
        False,
    ),
    ("two lockfiles disagree", [lock("==1.0"), lock("==1.1", file="uv.lock")], True),
    ("a lockfile range is no clue", [clue("==1.0"), lock(">=2")], False),
    ("'===' with a non-version is never outside a range", [clue(">=1"), clue("===foo")], False),
    ("'===' non-versions compare as text", [clue("===foo"), clue("===foo", file="b.txt")], False),
    ("different '===' non-versions", [clue("===foo"), clue("===bar", file="b.txt")], True),
]


@pytest.mark.parametrize(
    ("items", "expected"), [c[1:] for c in PY_CASES], ids=[c[0] for c in PY_CASES]
)
def test_python_conflicts(items: list[Evidence], expected: bool) -> None:
    """Each Python rule: conflict or not."""
    assert bool(find_conflicts(items, "python")) is expected


def pnpm(version: str) -> Evidence:
    """An entry of pnpm-lock.yaml's 'packages' list (no recorded range)."""
    item = lock(version, "pnpm-lock.yaml")
    item.source_type = "pnpm-lock"
    return item


def npm_alias(version: str, alias: str) -> Evidence:
    """A package.json alias: '"vue35": "npm:vue@3.5.42"'."""
    item = npm(version, "b.json")
    item.alias = alias
    return item


NODE_CASES = [
    ("dependencies and devDependencies pins differ", [npm("1.0.0"), npm("2.0.0", "b.json")], True),
    ("'v1.0.0' and '1.0.0' are one version", [npm("1.0.0"), npm("v1.0.0", "b.json")], False),
    ("pin outside a range", [npm("^1.2.0"), npm("2.0.0", "b.json")], True),
    ("pin inside a range", [npm("^1.2.0"), npm("1.5.0", "b.json")], False),
    (
        "lock entry for the asked range fits",
        [npm("^4.17.0"), lock("4.17.21", requested="^4.17.0")],
        False,
    ),
    (
        "lock entry for the asked range does not fit",
        [npm("^4.17.0"), lock("3.10.1", requested="^4.17.0")],
        True,
    ),
    (
        "stale lockfile: entry only for an older range, outside the new one",
        [npm("^4.17.0"), lock("3.10.1", requested="^3.10.0")],
        True,
    ),
    (
        "stale lockfile: entry for an older range that still fits the new one",
        [npm("^4.0.0"), lock("4.17.21", requested="^4.17.0")],
        False,
    ),
    (
        "lockfile holds the asked range next to another one (yarn copies)",
        [
            npm("^4.17.0"),
            lock("3.10.1", requested="^3.10.0"),
            lock("4.17.21", requested="^4.17.0"),
        ],
        False,
    ),
    (
        "a peer dependency is never compared with a stale lockfile entry",
        [
            clue("^4.0.0", requested="^4.0.0", tags=["peer"]),
            lock("3.10.1", requested="^3.10.0"),
        ],
        False,
    ),
    (
        "spacing in the recorded range is ignored",
        [npm(">=1 <2"), lock("3.0.0", requested=">=1  <2")],
        True,
    ),
    (
        "pnpm 'packages' copies are ignored when the file records ranges",
        [
            npm("^4.17.0"),
            lock("4.17.21", "pnpm-lock.yaml", requested="^4.17.0"),
            lock("3.10.1", "pnpm-lock.yaml"),
        ],
        False,
    ),
    (
        "a lockfile without ranges applies to all",
        [npm("^4.0.0"), lock("3.10.1", "npm-shrinkwrap.json")],
        True,
    ),
    (
        "two lockfiles disagree for one range",
        [
            lock("1.0.0", "yarn.lock", requested="^1.0.0"),
            lock("1.1.0", "package-lock.json", requested="^1.0.0"),
        ],
        True,
    ),
    (
        "lock entries for two ranges are not compared",
        [
            lock("1.0.0", "yarn.lock", requested="^1.0.0"),
            lock("2.0.0", "yarn.lock", requested="^2.0.0"),
        ],
        False,
    ),
    (
        "pnpm 'packages' copies never count (peer not installed here)",
        [npm(">=1.21.0"), pnpm("1.21.7"), pnpm("2.7.0")],
        False,
    ),
    (
        "unranged copies that disagree are skipped",
        [lock("1.0.0", "a.json"), lock("2.0.0", "b.json")],
        False,
    ),
    ("an alias is another copy", [npm("^3.5.46"), npm_alias("3.5.42", "vue35")], False),
    ("two clues of one alias", [npm_alias("3.5.42", "vue35"), npm_alias("3.5.40", "vue35")], True),
    ("workspace link is skipped", [npm("1.0.0"), clue("2.0.0", tags=["workspace"])], False),
    ("dist-tag is not a range", [npm("1.0.0"), npm("latest", "b.json")], False),
]


@pytest.mark.parametrize(
    ("items", "expected"), [c[1:] for c in NODE_CASES], ids=[c[0] for c in NODE_CASES]
)
def test_node_conflicts(items: list[Evidence], expected: bool) -> None:
    """Each Node rule: conflict or not."""
    assert bool(find_conflicts(items, "node")) is expected


def image(tags: list[str], ref: str = "", file: str = "Dockerfile") -> Evidence:
    """A container image clue."""
    return clue("", kind="infrastructure", file=file, tags=tags, ref=ref)


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([image(["image-digest"], "sha256:aa"), image(["image-digest"], "sha256:bb")], True),
        ([image(["image-digest"], "sha256:aa"), image(["image-digest"], "sha256:aa")], False),
        ([image(["image-tag"]), image(["image-tag"], file="compose.yaml")], False),
        ([image(["image-digest"], "sha256:aa"), image(["image-latest"])], False),
    ],
    ids=["two digests", "same digest", "different tags", "digest and latest"],
)
def test_image_conflicts(items: list[Evidence], expected: bool) -> None:
    """Images conflict only when two different digests are named (owner decision)."""
    assert bool(find_conflicts(items, "docker")) is expected


def test_conflict_sentences_name_the_files_and_lines() -> None:
    """Each conflict is one plain sentence; repeats are dropped."""
    items = [clue("==1.0", line=3), clue(">=2", file="pyproject.toml", line=7), lock("==2.1")]
    assert [c.message for c in find_conflicts(items, "python")] == [
        "requirements.txt line 3 has version 1.0, but poetry.lock line 1 has version 2.1.",
        "requirements.txt line 3 has version 1.0, which is outside the range '>=2' from "
        "pyproject.toml line 7.",
    ]
    digests = [image(["image-digest"], "sha256:aa"), image(["image-digest"], "sha256:bb", "c.yml")]
    assert [c.message for c in find_conflicts(digests, "docker")] == [
        "Dockerfile line 1 pins digest sha256:aa, but c.yml line 1 pins digest sha256:bb."
    ]


def test_a_conflict_says_whether_a_lockfile_is_involved() -> None:
    """Lockfile vs manifest → with_lockfile (OBS-03); manifest vs manifest → not (OBS-10)."""
    with_lock = find_conflicts([clue("==1.0"), lock("==1.1")], "python")
    between_files = find_conflicts([clue("==1.0"), clue("==2.0", file="dev.txt")], "python")
    assert [c.with_lockfile for c in with_lock + between_files] == [True, False]
    assert [item.file_path for item in between_files[0].items] == ["dev.txt", "requirements.txt"]
