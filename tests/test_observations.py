"""Tests for observations (spec 5.11): each code fires and doesn't fire; the order is stable."""

import random

import pytest

from analyzer.models import Evidence, Observation, Project
from analyzer.observations import build_observations
from analyzer.reconcile import NOTE_NOT_PROOF, reconcile

PY = "python:."
NODE = "node:."


def ev(
    name: str,
    spec: str = "",
    *,
    kind: str = "declared",
    file: str = "requirements.txt",
    line: int = 1,
    project: str = PY,
    scope: str = "runtime",
    tags: list[str] | None = None,
    source_type: str = "requirements",
    requested: str = "",
    marker: str = "",
    ref: str = "",
    location: str = "",
    ecosystem: str = "",
) -> Evidence:
    """One evidence item; defaults make a runtime requirements.txt line in python:."""
    return Evidence(
        kind=kind,
        raw_name=name,
        version_spec=spec,
        file_path=file,
        line=line,
        line_text="",
        project_id=project,
        scope=scope,
        file_url=f"https://example.test/{file}#L{line}",
        source_type=source_type,
        tags=tags or [],
        requested=requested,
        marker=marker,
        ref=ref,
        location=location,
        ecosystem=ecosystem,
    )


def lock(name: str, version: str, source_type: str = "poetry-lock", **changes) -> Evidence:
    """A lockfile entry."""
    changes.setdefault("file", f"{source_type}.file")
    tags = ["lock-entry", *changes.pop("tags", [])]
    return ev(name, version, kind="resolved", tags=tags, source_type=source_type, **changes)


def imp(name: str, project: str = PY, tags: list[str] | None = None) -> Evidence:
    """A static import (mapped exactly)."""
    item = ev(name, kind="observed", file="app.py", line=3, project=project, tags=tags,
              source_type="")  # fmt: skip
    item.package, item.mapping = name, "exact"
    return item


def npm(name: str, spec: str, scope: str = "runtime", **changes) -> Evidence:
    """A package.json declaration in node:."""
    return ev(name, spec, file="package.json", project=NODE, scope=scope,
              source_type="package-json", requested=spec, **changes)  # fmt: skip


def project(project_id: str = PY, lockfiles: list[str] | None = None, **changes) -> Project:
    """A project; python:. with requirements.txt and no lockfile unless told otherwise."""
    ecosystem, path = project_id.split(":", 1)
    manifest = "package.json" if ecosystem == "node" else "requirements.txt"
    return Project(id=project_id, path=path, ecosystem=ecosystem, manifests=[manifest],
                   lockfiles=lockfiles or [], **changes)  # fmt: skip


def observe(
    evidence: list[Evidence],
    projects: list[Project] | None = None,
    scanned: set[str] | None = None,
) -> list[Observation]:
    """Reconcile the evidence, then build the observations."""
    dependencies = reconcile(evidence, scanned if scanned is not None else {PY, NODE})
    return build_observations(
        projects or [], dependencies, evidence, lambda path: f"https://example.test/{path}"
    )


def codes(observations: list[Observation]) -> list[tuple[str, str, str | None]]:
    """(code, severity, dependency) per observation."""
    return [(o.code, o.severity, o.dependency) for o in observations]


def only(code: str, observations: list[Observation]) -> list[Observation]:
    """The observations with one code."""
    return [o for o in observations if o.code == code]


# --- one test per code: fires / doesn't fire -----------------------------------------------


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ([ev("requests"), imp("requests")], [("OBS-01", "warning", "requests")]),
        ([ev("requests"), lock("requests", "==2.32.3"), imp("requests")],
         [("OBS-01", "info", "requests")]),  # the lockfile pins it
        ([ev("requests", ">=2"), imp("requests")], []),
        ([ev("requests"), ev("requests", "==2.0", file="dev.txt"), imp("requests")],
         [("OBS-09", "info", "requests")]),  # one declaration has a version
        ([ev("lib", tags=["git", "git-commit"], ref="a" * 40), imp("lib")], []),
        ([npm("ui", ""), lock("ui", "", "npm-lock", project=NODE, tags=["workspace"]),
          imp("ui", NODE)], []),  # another package of this repo
    ],
    ids=["no version", "locked", "has range", "one has version", "git", "workspace"],
)  # fmt: skip
def test_obs01_no_version(evidence: list[Evidence], expected: list) -> None:
    """OBS-01: declared without a version constraint."""
    assert codes(only("OBS-01", observe(evidence)) + only("OBS-09", observe(evidence))) == expected


def test_obs01_message() -> None:
    """The info message names where the version comes from."""
    found = only("OBS-01", observe([ev("rich"), lock("rich", "==13.9.2"), imp("rich")]))
    assert found[0].message == (
        "'rich' is declared without a version constraint; the lockfile pins 13.9.2."
    )
    assert [(link.file, link.line) for link in found[0].evidence] == [("requirements.txt", 1)]


@pytest.mark.parametrize(
    ("evidence", "proj", "expected"),
    [
        ([ev("a", ">=1")], project(), [("OBS-02", "warning", None)]),
        ([ev("a", "==1.0"), ev("b", "==2")], project(), [("OBS-02", "info", None)]),
        ([ev("a", ">=1"), ev("a", "==1.4", tags=["constraint"], file="c.txt")], project(),
         [("OBS-02", "info", None)]),  # a constraints file pins it
        ([ev("a", tags=["git", "git-commit"], ref="b" * 40)], project(),
         [("OBS-02", "info", None)]),
        ([ev("a", ">=1")], project(lockfiles=["Pipfile.lock"]), []),
        ([], project(), []),  # declares nothing
        ([ev("a", "", tags=["local"], location="../a")], project(), []),
        ([ev("a", ">=1")], project(has_manifest=False), []),
        ([ev("redis", kind="infrastructure", project="infrastructure:.", ecosystem="docker",
             source_type="compose", tags=["image-tag"], spec="7")],
         Project(id="infrastructure:.", path=".", ecosystem="docker", has_manifest=False), []),
        ([ev("flask", "==3", source_type="dockerfile", file="Dockerfile")], project(), []),
    ],
    ids=["range", "all pinned", "constraint pins", "git commit", "has lockfile", "nothing",
         "only local", "no manifest", "infrastructure", "only Dockerfile RUN"],
)  # fmt: skip
def test_obs02_no_lockfile(evidence: list[Evidence], proj: Project, expected: list) -> None:
    """OBS-02: a manifest but no lockfile (info when every package is pinned)."""
    assert codes(only("OBS-02", observe(evidence, [proj]))) == expected


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        # a lockfile version that clashes with the manifest
        ([ev("a", "==1.0"), lock("a", "==1.1")], 1),
        # Poetry package missing from poetry.lock (which lists other packages)
        ([ev("a", "^1", source_type="poetry", file="pyproject.toml"), lock("b", "==1.0")], 1),
        ([ev("a", ">=1", source_type="pyproject", file="pyproject.toml"),
          lock("b", "==1.0", "uv-lock")], 1),
        ([ev("a", ">=1", source_type="pipfile", file="Pipfile"),
          lock("b", "==1.0", "pipfile-lock")], 1),
        # present in its lockfile
        ([ev("a", "^1", source_type="poetry", file="pyproject.toml"), lock("a", "==1.2")], 0),
        # requirements.txt has no lockfile of its own
        ([ev("a", ">=1"), lock("b", "==1.0")], 0),
        # Pipfile with only a poetry.lock: not its lockfile
        ([ev("a", ">=1", source_type="pipfile", file="Pipfile"), lock("b", "==1.0")], 0),
        # build requirements are not locked
        ([ev("setuptools", ">=61", source_type="pyproject", scope="build"),
          lock("b", "==1.0", "uv-lock")], 0),
        # no lockfile was read for this project
        ([ev("a", "^1", source_type="poetry", file="pyproject.toml")], 0),
    ],
    ids=["version clash", "poetry missing", "uv missing", "pipfile missing", "present",
         "requirements", "wrong lockfile", "build", "no lockfile"],
)  # fmt: skip
def test_obs03_python(evidence: list[Evidence], expected: int) -> None:
    """OBS-03 for Python: clashes and packages missing from their manifest's lockfile."""
    found = only("OBS-03", observe(evidence))
    assert len(found) == expected
    assert all(o.severity == "warning" for o in found)


def node_lock(name: str, version: str, requested: str = "", source_type: str = "yarn-lock"):
    """A Node lockfile entry in node:."""
    return lock(name, version, source_type, project=NODE, requested=requested)


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ([npm("a", "^2.0.0"), node_lock("a", "2.1.0", "^2.0.0")], ""),
        ([npm("a", "^2.0.0"), node_lock("a", "1.5.0", "^1.0.0")], "the lockfile is out of date"),
        ([npm("a", "^2.0.0"), node_lock("b", "1.0.0", "^1.0.0")], "missing from the lockfile"),
        ([npm("a", "^2.0.0"), node_lock("b", "1.0.0", "^1.0.0", "pnpm-lock"),
          node_lock("a", "2.1.0", "", "pnpm-lock")], "missing from the lockfile"),
        ([npm("a", "^2.0.0"), node_lock("a", "2.1.0", "", "npm-lock")], ""),  # npm v1
        ([npm("a", "^2.0.0", scope="peer"), node_lock("b", "1.0.0", "^1.0.0")], ""),
        ([npm("a", "^2.0.0", scope="optional", tags=["peer"]), node_lock("b", "1.0.0", "^1")],
         ""),
        ([npm("a", "workspace:*", tags=["workspace"]), node_lock("b", "1.0.0", "^1.0.0")], ""),
    ],
    ids=["matches", "stale", "missing", "pnpm catalogue only", "npm v1", "peer",
         "optional peer", "workspace"],
)  # fmt: skip
def test_obs03_node(evidence: list[Evidence], expected: str) -> None:
    """OBS-03 for Node: a stale lockfile (other ranges only) or a missing package."""
    found = only("OBS-03", observe(evidence))
    if not expected:
        assert found == []
    else:
        assert len(found) == 1 and expected in found[0].message


def test_obs03_stale_message() -> None:
    """A stale entry whose version still fits the new range: the lockfile is only out of date.
    The message names the lockfile, the ranges it records and what is asked now."""
    found = only("OBS-03", observe([npm("a", "^1.2.0"), node_lock("a", "1.5.0", "^1.0.0")]))
    assert found[0].message == (
        "yarn-lock.file records 'a' only for '^1.0.0', but package.json line 1 asks for "
        "'^1.2.0'; the lockfile looks out of date."
    )


def test_obs03_stale_and_incompatible_is_one_conflict() -> None:
    """A stale entry whose version is outside the new range is a conflict: exactly one OBS-03
    (from the conflict check, not a second 'out of date' one) and the row is Conflicting."""
    evidence = [npm("a", "^2.0.0"), node_lock("a", "1.5.0", "^1.0.0")]
    found = only("OBS-03", observe(evidence))
    assert [item.message for item in found] == [
        "Manifest and lockfile disagree: yarn-lock.file line 1 installed version 1.5.0 for "
        "'^1.0.0', which is outside the range '^2.0.0' from package.json line 1; the lockfile "
        "is out of date."
    ]


def test_obs04_and_obs05() -> None:
    """Imported but not declared → OBS-04 (warning); declared but not observed → OBS-05 (info,
    with the disclaimer); declared and observed → neither."""
    found = observe([imp("six"), ev("requests", ">=2"), ev("flask", ">=3"), imp("flask")])
    assert codes(only("OBS-04", found) + only("OBS-05", found)) == [
        ("OBS-04", "warning", "six"),
        ("OBS-05", "info", "requests"),
    ]
    assert only("OBS-05", found)[0].message.endswith(NOTE_NOT_PROOF)
    assert only("OBS-04", found)[0].evidence[0].file == "app.py"


def test_obs05_needs_a_scanned_project() -> None:
    """Without a source scan the status is 'Unable to determine' and there is no OBS-05."""
    assert only("OBS-05", observe([ev("requests", ">=2")], scanned=set())) == []


def test_obs04_unknown_mapping_says_so() -> None:
    """An undeclared import no rule matched says its name is only assumed."""
    item = imp("foo")
    item.mapping = "unmapped"
    assert only("OBS-04", observe([item]))[0].message.endswith(
        "Its package name is only assumed from the import name."
    )


def image(tags: list[str], spec: str = "") -> Evidence:
    """A Compose image clue."""
    return ev("redis", spec, kind="infrastructure", project="infrastructure:.",
              ecosystem="docker", source_type="compose", file="compose.yaml",
              tags=tags)  # fmt: skip


@pytest.mark.parametrize(
    ("tags", "fires"),
    [(["image-latest"], True), (["image-untagged"], True), (["image-tag"], False),
     (["image-digest"], False)],
)  # fmt: skip
def test_obs06_mutable_image_tag(tags: list[str], fires: bool) -> None:
    """OBS-06: 'latest' or no tag."""
    assert bool(only("OBS-06", observe([image(tags)]))) is fires


@pytest.mark.parametrize(
    ("tags", "ref", "expected"),
    [
        (["git", "git-branch"], "main", "points to 'main' instead"),
        (["git", "git-branch"], "", "points to no ref (the default branch) instead"),
        (["git", "git-commit"], "c" * 40, ""),
    ],
)
def test_obs07_git_branch(tags: list[str], ref: str, expected: str) -> None:
    """OBS-07: a git dependency on a branch or without a ref."""
    found = only("OBS-07", observe([ev("lib", tags=tags, ref=ref), imp("lib")]))
    assert [expected in o.message for o in found] == ([True] if expected else [])


def test_obs08_local_path() -> None:
    """OBS-08: a local-path dependency (info), naming the path."""
    found = observe([ev("lib", tags=["local"], location="../lib"), imp("lib"), ev("x", ">=1")])
    assert [(o.code, o.severity, o.message) for o in only("OBS-08", found)] == [
        ("OBS-08", "info", "'lib' is installed from ../lib, so it can't be installed or checked "
         "independently of this repository."),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("evidence", "fires"),
    [
        ([ev("a", ">=1"), ev("a", ">=1", file="dev.txt", scope="dev")], True),
        ([ev("a", ">=1"), ev("a", ">=1", line=2)], True),  # twice in one file
        ([npm("a", "^1", scope="peer"), npm("a", "^1", scope="dev", line=2)], False),
        ([npm("a", "^1", scope="peer"), npm("a", "^1", line=2)], True),  # peer + runtime
        ([ev("a", "==1", marker="python_version<'3.8'"),
          ev("a", "==2", marker="python_version>='3.8'", line=2)], False),
        ([ev("a", "==1", marker="sys_platform=='win32'"),
          ev("a", ">=1", marker="sys_platform=='win32'", line=2)], True),
        ([ev("a", ">=1"), ev("a", ">=1", file="pyproject.toml", scope="optional")], False),
        ([ev("a", ">=1", tags=["group"], scope="test"),
          ev("a", ">=1", tags=["group"], scope="dev", line=2)], False),
        ([ev("a", ">=1"), ev("a", ">=1", tags=["group"], scope="dev", line=2)], False),
        ([ev("a", ">=1"), ev("a", "==1.4", file="c.txt", tags=["constraint"])], False),
        ([ev("a", ">=1"), ev("a", "==1.4", file="Dockerfile", source_type="dockerfile")], False),
    ],
    ids=["two files", "one file", "peer + dev", "peer + runtime", "different markers",
         "same marker", "python extra", "two groups", "runtime + group", "constraint",
         "Dockerfile RUN"],
)  # fmt: skip
def test_obs09_duplicates(evidence: list[Evidence], fires: bool) -> None:
    """OBS-09: declared more than once (with the owner's exceptions)."""
    assert bool(only("OBS-09", observe(evidence))) is fires


def test_obs10_conflict_between_manifests_obs03_with_a_lockfile() -> None:
    """A clash between two manifests is OBS-10; between a manifest and a lockfile OBS-03."""
    between_files = observe([ev("a", "==1.0"), ev("a", "==2.0", file="dev.txt"), imp("a")])
    with_lock = observe([ev("b", "==1.0"), lock("b", "==1.1"), imp("b")])
    assert codes(only("OBS-10", between_files)) == [("OBS-10", "warning", "a")]
    assert only("OBS-03", between_files) == []
    assert codes(only("OBS-03", with_lock)) == [("OBS-03", "warning", "b")]
    assert only("OBS-10", with_lock) == []
    assert only("OBS-10", between_files)[0].message.startswith(
        "Conflicting versions across files: dev.txt line 1 has version 2.0, but "
        "requirements.txt line 1 has version 1.0."
    )


def test_obs11_several_lockfiles() -> None:
    """OBS-11: more than one lockfile in a project; links to each."""
    proj = project(NODE, lockfiles=["package-lock.json", "yarn.lock"])
    found = only("OBS-11", observe([npm("a", "^1")], [proj]))
    assert codes(found) == [("OBS-11", "warning", None)]
    assert [link.url for link in found[0].evidence] == [
        "https://example.test/package-lock.json",
        "https://example.test/yarn.lock",
    ]
    assert only("OBS-11", observe([npm("a", "^1")], [project(NODE, ["yarn.lock"])])) == []


@pytest.mark.parametrize(
    ("evidence", "fires"),
    [
        ([ev("a", ">=1"), imp("a", tags=["dynamic"])], True),
        ([imp("a", tags=["dynamic"])], True),  # not declared either
        ([ev("a", ">=1"), imp("a", tags=["dynamic"]), imp("a")], False),
        ([ev("a", ">=1")], False),
    ],
    ids=["declared", "undeclared", "also static", "no import"],
)
def test_obs12_dynamic_only(evidence: list[Evidence], fires: bool) -> None:
    """OBS-12: only loaded by a dynamic import."""
    assert bool(only("OBS-12", observe(evidence))) is fires


def test_obs12_not_when_a_script_uses_it() -> None:
    """A package.json script counts as use too."""
    script = ev("a", kind="referenced", file="package.json", project=NODE, source_type="",
                location="build")  # fmt: skip
    evidence = [npm("a", "^1"), imp("a", NODE, tags=["dynamic"]), script]
    assert only("OBS-12", observe(evidence)) == []


@pytest.mark.parametrize(
    ("evidence", "fires"),
    [
        ([ev("gunicorn", "==22", file="Dockerfile", source_type="dockerfile")], True),
        ([ev("gunicorn", "==22", file="Dockerfile", source_type="dockerfile"),
          ev("gunicorn", ">=22")], False),
        ([ev("gunicorn", ">=22")], False),
        ([ev("pip", "", file="Dockerfile", source_type="dockerfile")], False),
    ],
    ids=["only RUN", "RUN + manifest", "manifest", "installer upgrade"],
)  # fmt: skip
def test_obs13_dockerfile_only(evidence: list[Evidence], fires: bool) -> None:
    """OBS-13: installed only by a Dockerfile RUN line."""
    assert bool(only("OBS-13", observe(evidence))) is fires


# --- order and filtering ----------------------------------------------------------------------


def busy_evidence() -> list[Evidence]:
    """Clues that give observations of several codes, severities and projects."""
    return [
        ev("b"),
        ev("a", ">=1"),
        imp("z"),
        ev("lib", tags=["local"], location="../lib"),
        npm("x", "1.0.0"),
        npm("x", "2.0.0", scope="dev", line=2),
        image(["image-latest"]),
    ]


def test_order_is_project_severity_code_name() -> None:
    """Warnings before info inside a project; projects A-Z; codes and names A-Z."""
    found = observe(busy_evidence(), [project(), project(NODE)])
    keys = [(o.project_id, o.severity, o.code, o.dependency) for o in found]
    assert keys == [
        ("infrastructure:.", "warning", "OBS-06", "redis"),
        ("node:.", "warning", "OBS-10", "x"),
        ("node:.", "info", "OBS-02", None),  # both of x's versions are exact pins
        ("node:.", "info", "OBS-09", "x"),
        ("python:.", "warning", "OBS-01", "b"),
        ("python:.", "warning", "OBS-02", None),
        ("python:.", "warning", "OBS-04", "z"),
        ("python:.", "info", "OBS-05", "a"),
        ("python:.", "info", "OBS-05", "b"),
        ("python:.", "info", "OBS-05", "lib"),
        ("python:.", "info", "OBS-08", "lib"),
    ]


def test_order_does_not_depend_on_input_order() -> None:
    """Shuffled evidence and projects give the very same list."""
    expected = observe(busy_evidence(), [project(), project(NODE)])
    for seed in range(5):
        evidence, projects = busy_evidence(), [project(), project(NODE)]
        random.Random(seed).shuffle(evidence)
        random.Random(seed).shuffle(projects)
        assert observe(evidence, projects) == expected


def test_only_shown_rows_get_dependency_observations() -> None:
    """Rows hidden by include_dev get no observations; project ones still come."""
    evidence = [ev("pytest", ">=8", scope="dev"), ev("flask", ">=3")]
    dependencies = [d for d in reconcile(evidence, {PY}) if d.name == "flask"]
    found = build_observations([project()], dependencies, evidence, lambda path: path)
    assert codes(found) == [("OBS-02", "warning", None), ("OBS-05", "info", "flask")]


def test_links_are_unique_per_line() -> None:
    """One evidence link per file and line, even when several clues share it."""
    found = only("OBS-09", observe([ev("a", ">=1"), ev("a", ">=1", line=2), ev("a", ">=1")]))
    assert [(link.file, link.line) for link in found[0].evidence] == [
        ("requirements.txt", 1),
        ("requirements.txt", 2),
    ]


def test_obs03_skips_packages_of_the_same_workspace() -> None:
    """Inside a workspace, a member asked for by plain range is linked from the repo, so no
    lockfile lists it; a project outside the workspace installs it from the registry."""
    member = "node:packages/dom"
    evidence = [
        ev("scheduler", "^0.28.0", file="packages/dom/package.json", project=member,
           source_type="package-json", requested="^0.28.0"),
        lock("other", "1.0.0", "yarn-lock", project=member, requested="^1.0.0"),
    ]  # fmt: skip
    lib = project("node:packages/scheduler", info={"name": "scheduler"}, workspace_root=".")
    dom = project(member, ["yarn.lock"], workspace_root=".")
    assert only("OBS-03", observe(evidence, [project(NODE, ["yarn.lock"]), lib, dom])) == []
    dom.workspace_root = None  # e.g. fixtures/art: its own yarn.lock, outside the workspace
    assert len(only("OBS-03", observe(evidence, [project(NODE, ["yarn.lock"]), lib, dom]))) == 1


def test_obs03_no_stale_note_for_an_overridden_package() -> None:
    """The root's yarn 'resolutions' force '@types/node' to 18.x, so a lockfile that records
    only 18.x is not out of date, for the root and for its workspace members."""
    root = project(NODE, ["yarn.lock"], overrides=["@types/node"])
    member = project("node:packages/a", ["yarn.lock"], workspace_root=".")
    evidence = [
        npm("@types/node", "^18.14"),
        node_lock("@types/node", "18.19.0", "18.x"),
        ev("@types/node", "*", file="packages/a/package.json", project="node:packages/a",
           source_type="package-json", requested="*"),
        lock("@types/node", "18.19.0", "yarn-lock", project="node:packages/a", requested="18.x"),
    ]  # fmt: skip
    assert only("OBS-03", observe(evidence, [root, member])) == []
    root.overrides = []
    assert len(only("OBS-03", observe(evidence, [root, member]))) == 2
