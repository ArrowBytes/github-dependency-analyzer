"""Tests for name normalization and the basic M1 reconciler."""

import pytest

from analyzer.models import Evidence
from analyzer.normalize import (
    normalize_image_name,
    normalize_name,
    normalize_npm_name,
    normalize_python_name,
)
from analyzer.reconcile import (
    NOTE_DYNAMIC_ONLY,
    NOTE_NO_IMPORTS,
    NOTE_NOT_FOUND,
    STATUS_DECLARED_OBSERVED,
    STATUS_INFRASTRUCTURE,
    STATUS_UNABLE,
    exact_pin,
    reconcile,
    transitive_counts,
    unmatched_imports,
    version_certainty,
)


def declared(
    name: str,
    spec: str = "",
    line: int = 1,
    project_id: str = "python:.",
    tags: list[str] | None = None,
    scope: str = "runtime",
    ref: str = "",
) -> Evidence:
    """A 'declared' Evidence item for tests."""
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec=spec,
        file_path="requirements.txt",
        line=line,
        line_text=f"{name}{spec}",
        project_id=project_id,
        scope=scope,
        tags=tags or [],
        ref=ref,
    )


def locked(name: str, spec: str, project_id: str = "python:.", tags: list[str] | None = None):
    """A lockfile ('resolved') Evidence item for tests."""
    return Evidence(
        kind="resolved",
        raw_name=name,
        version_spec=spec,
        file_path="Pipfile.lock",
        line=1,
        line_text="",
        project_id=project_id,
        scope="runtime",
        tags=["lock-entry", *(tags or [])],
    )


def constraint(name: str, spec: str) -> Evidence:
    """An entry from a '-c' constraints file."""
    return declared(name, spec, tags=["constraint"])


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Flask", "flask"),
        ("python_dotenv", "python-dotenv"),
        ("zope.interface", "zope-interface"),
        ("Foo__Bar--Baz..Qux", "foo-bar-baz-qux"),
        ("requests", "requests"),
    ],
)
def test_normalize_python_name(raw: str, normalized: str) -> None:
    """Names are lowercased and runs of '-', '_', '.' become one '-' (PEP 503)."""
    assert normalize_python_name(raw) == normalized


@pytest.mark.parametrize(
    ("spec", "version"),
    [
        ("==1.2.3", "1.2.3"),
        ("===1.0", "1.0"),
        ("==1.*", None),
        (">=1.0", None),
        ("<2,>=1", None),
        ("", None),
        ("not a spec", None),
    ],
)
def test_exact_pin(spec: str, version: str | None) -> None:
    """Only a single exact pin counts as an exact version."""
    assert exact_pin(spec) == version


SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([declared("x", "==3.1.3")], ("exact", "pinned in manifest", "3.1.3")),
        ([declared("x", "<3,>=2.31")], ("constrained", "range in manifest", None)),
        ([declared("x", "==1.*")], ("constrained", "range in manifest", None)),
        ([declared("x")], ("unbounded", "none", None)),
        ([declared("x", ">=1"), locked("x", "==1.4.2")], ("exact", "lockfile", "1.4.2")),
        ([declared("x", "==1.0"), locked("x", "==1.4.2")], ("exact", "lockfile", "1.4.2")),
        ([declared("x", tags=["git", "git-commit"], ref=SHA)], ("exact", "git commit", SHA)),
        (
            [declared("x", tags=["git", "git-branch"], ref="main")],
            ("unbounded", "git branch", None),
        ),
        ([declared("x"), constraint("x", "==2.0")], ("exact", "constraints file", "2.0")),
        (
            [declared("x"), constraint("x", ">=2")],
            ("constrained", "range in constraints file", None),
        ),
        ([declared("x", tags=["env-var"])], ("unknown", "unable to determine", None)),
        ([declared("x", tags=["local"])], ("unknown", "unable to determine", None)),
        ([declared("x", tags=["url"]), declared("x")], ("unbounded", "none", None)),
        ([locked("x", "")], ("unbounded", "none", None)),
    ],
)
def test_version_certainty(items: list[Evidence], expected: tuple) -> None:
    """First matching rule wins: lockfile > git commit > manifest pin > constraint pin > range
    > git branch > unknown-only (env var / local / URL) > unbounded."""
    assert version_certainty(items) == expected


def test_spellings_are_merged_and_all_evidence_is_kept() -> None:
    """'Python_Dotenv' and 'python-dotenv' become one dependency with both evidence items."""
    dependencies = reconcile([declared("Python_Dotenv", line=1), declared("python-dotenv", line=5)])
    assert len(dependencies) == 1
    assert dependencies[0].name == "python-dotenv"
    assert [e.line for e in dependencies[0].evidence] == [1, 5]


def test_same_name_in_different_projects_stays_separate() -> None:
    """The merge key includes the project, so two projects keep their own entries."""
    dependencies = reconcile([declared("flask", project_id="a"), declared("flask", project_id="b")])
    assert [d.project_id for d in dependencies] == ["a", "b"]


def test_output_is_sorted_and_status_is_unable_to_determine() -> None:
    """Dependencies are sorted by name; without import scanning the status is honest."""
    dependencies = reconcile([declared("requests"), declared("Flask", "==3.1.3")])
    assert [d.name for d in dependencies] == ["flask", "requests"]
    assert all(d.status == STATUS_UNABLE and d.observed is False for d in dependencies)
    assert dependencies[0].version_certainty == "exact"
    assert dependencies[0].resolved_version == "3.1.3"
    assert dependencies[0].notes


def test_lock_and_constraint_only_names_are_not_dependencies() -> None:
    """Only directly declared names become dependencies; the rest are counted per project."""
    evidence = [
        declared("flask", ">=3"),
        locked("flask", "==3.1.3"),
        locked("werkzeug", "==3.1.3"),
        constraint("urllib3", "==2.2.3"),
        locked("click", "==8.1.7", project_id="python:api"),
    ]
    dependencies = reconcile(evidence)
    assert [d.name for d in dependencies] == ["flask"]
    assert transitive_counts(evidence) == {"python:.": 2, "python:api": 1}


def test_lock_evidence_is_kept_but_adds_no_scope_or_spec() -> None:
    """The dependency keeps every clue; scopes and declared specs come from declarations."""
    flask = reconcile([declared("flask", ">=3", scope="dev"), locked("flask", "==3.1.3")])[0]
    assert flask.scopes == ["dev"]
    assert flask.declared_specs == [">=3"]
    assert [e.kind for e in flask.evidence] == ["declared", "resolved"]
    assert flask.resolved_version == "3.1.3"


# --- Node (M5a) -------------------------------------------------------------------------------

NODE = "node:web"


def node_declared(
    name: str,
    spec: str = "",
    tags: list[str] | None = None,
    scope: str = "runtime",
    requested: str = "",
) -> Evidence:
    """A package.json declaration for the node:web project (requested = the spec as written)."""
    item = declared(name, spec, project_id=NODE, tags=tags, scope=scope)
    item.requested = requested
    return item


def node_locked(
    name: str,
    version: str,
    tags: list[str] | None = None,
    requested: str = "",
    file_path: str = "requirements.txt",
) -> Evidence:
    """A lockfile entry for the node:web project (plain version, no '==')."""
    item = locked(name, version, project_id=NODE, tags=tags)
    item.requested = requested
    item.file_path = file_path
    return item


def script(name: str, script_name: str) -> Evidence:
    """A 'referenced' clue: package.json script script_name runs name's command."""
    return Evidence(
        kind="referenced",
        raw_name=name,
        version_spec="",
        file_path="package.json",
        line=3,
        line_text="",
        project_id=NODE,
        scope="",
        tags=["script"],
        location=script_name,
    )


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("React", "react"),
        ("@Babel/Core", "@babel/core"),
        ("lodash.merge", "lodash.merge"),
        ("my_pkg", "my_pkg"),
    ],
)
def test_normalize_npm_name(raw: str, normalized: str) -> None:
    """npm names: lowercase only; dots, underscores and @scope/ are kept."""
    assert normalize_npm_name(raw) == normalized
    assert normalize_name(raw, "node") == normalized


def test_normalize_name_picks_the_ecosystem_rule() -> None:
    """The same text normalizes differently for Python and npm."""
    assert normalize_name("My_Pkg", "python") == "my-pkg"
    assert normalize_name("My_Pkg", "node") == "my_pkg"


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (
            [node_declared("react", "^18.0.0"), node_locked("react", "18.3.1")],
            ("exact", "lockfile", "18.3.1"),
        ),
        ([node_declared("lodash", "4.17.21")], ("exact", "pinned in manifest", "4.17.21")),
        ([node_declared("lodash", "^4.17.0")], ("constrained", "range in manifest", None)),
        ([node_declared("chalk", "", ["dist-tag"])], ("unbounded", "none", None)),
        (
            [node_declared("x", "", ["git", "git-commit"])],
            ("exact", "git commit", ""),
        ),
        ([node_declared("x", "", ["git", "git-branch"])], ("unbounded", "git branch", None)),
        ([node_declared("ui", "", ["workspace"])], ("unknown", "workspace package", None)),
        (
            [node_declared("ui", "^1.0.0"), node_locked("ui", "", ["workspace"])],
            ("unknown", "workspace package", None),
        ),
        ([node_declared("x", "", ["catalog"])], ("unknown", "unable to determine", None)),
        ([node_declared("x", "", ["url"])], ("unknown", "unable to determine", None)),
        ([node_declared("x", "", ["local"])], ("unknown", "unable to determine", None)),
    ],
)
def test_node_version_certainty(items: list[Evidence], expected: tuple) -> None:
    """Node rows of the certainty table (plain versions, not '==1.2.3')."""
    assert version_certainty(items, "node") == expected


def test_npm_names_are_grouped_case_insensitively() -> None:
    """'React' in package.json and 'react' in the lockfile are one dependency, ecosystem node."""
    [dependency] = reconcile([node_declared("React", "^18.0.0"), node_locked("react", "18.3.1")])
    assert (dependency.name, dependency.ecosystem, dependency.resolved_version) == (
        "react",
        "node",
        "18.3.1",
    )
    assert len(dependency.evidence) == 2


def test_npm_names_keep_dots_and_underscores() -> None:
    """Unlike Python, 'lodash.merge' and 'lodash-merge' are different npm packages."""
    dependencies = reconcile([node_declared("lodash.merge"), node_declared("lodash-merge")])
    assert [d.name for d in dependencies] == ["lodash-merge", "lodash.merge"]


def test_script_reference_means_declared_and_observed() -> None:
    """Owner decision (M5): a package run by a script is observed; others stay unable."""
    jest, react = reconcile(
        [
            node_declared("jest", "^29.0.0", scope="dev"),
            script("jest", "test"),
            script("jest", "ci"),
            node_declared("react", "^18.0.0"),
        ]
    )
    assert (jest.status, jest.observed, jest.scopes) == (STATUS_DECLARED_OBSERVED, True, ["dev"])
    assert jest.notes == ["Run by package.json script(s): ci, test."]
    assert (react.status, react.observed) == (STATUS_UNABLE, False)


def test_workspace_links_are_not_transitive() -> None:
    """A lockfile link to a sibling workspace package is not a dependency of a dependency."""
    counts = transitive_counts(
        [
            node_declared("react", "^18.0.0"),
            node_locked("react", "18.3.1"),
            node_locked("loose-envify", "1.4.0"),
            node_locked("ui", "", ["workspace"]),
        ]
    )
    assert counts == {NODE: 1}


# --- Node lockfile matching (M5b) -------------------------------------------------------------


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (  # yarn: two lodash copies, package.json asked ^4.17.0
            [
                node_declared("lodash", "^4.17.0", requested="^4.17.0"),
                node_locked("lodash", "3.10.1", requested="^3.10.0", file_path="yarn.lock"),
                node_locked("lodash", "4.17.21", requested="^4.17.0", file_path="yarn.lock"),
            ],
            ("exact", "lockfile", "4.17.21"),
        ),
        (  # spacing differences don't matter
            [
                node_declared("a", ">= 1 <2", requested=">= 1   <2"),
                node_locked("a", "1.5.0", requested=">= 1 <2", file_path="yarn.lock"),
            ],
            ("exact", "lockfile", "1.5.0"),
        ),
        (  # lockfile records ranges, none matches package.json: out of date, no version
            [
                node_declared("a", "^2.0.0", requested="^2.0.0"),
                node_locked("a", "1.5.0", requested="^1.0.0", file_path="yarn.lock"),
            ],
            ("constrained", "range in manifest", None),
        ),
        (  # pnpm: importer entry outdated, so the 'packages' copy of that file is not used
            [
                node_declared("a", "^2.0.0", requested="^2.0.0"),
                node_locked("a", "1.5.0", requested="^1.0.0", file_path="pnpm-lock.yaml"),
                node_locked("a", "1.5.0", file_path="pnpm-lock.yaml"),
            ],
            ("constrained", "range in manifest", None),
        ),
        (  # npm v1 records no ranges: one agreed version is used
            [
                node_declared("a", "^1.0.0", requested="^1.0.0"),
                node_locked("a", "1.5.0", file_path="package-lock.json"),
            ],
            ("exact", "lockfile", "1.5.0"),
        ),
        (  # ... but not when the copies disagree
            [
                node_declared("a", "^1.0.0", requested="^1.0.0"),
                node_locked("a", "1.5.0", file_path="package-lock.json"),
                node_locked("a", "1.6.0", file_path="package-lock.json"),
            ],
            ("constrained", "range in manifest", None),
        ),
        (  # an outdated yarn.lock does not stop npm v1's version from being used
            [
                node_declared("a", "^2.0.0", requested="^2.0.0"),
                node_locked("a", "1.5.0", requested="^1.0.0", file_path="yarn.lock"),
                node_locked("a", "2.1.0", file_path="package-lock.json"),
            ],
            ("exact", "lockfile", "2.1.0"),
        ),
    ],
)
def test_node_lock_entry_must_match_what_package_json_asked(
    items: list[Evidence], expected: tuple
) -> None:
    """The matching rule (owner decision, M5b) for several versions of one name."""
    assert version_certainty(items, "node") == expected


def test_python_lock_entries_ignore_the_matching_rule() -> None:
    """Python lockfiles record no ranges; the first exact lock version is still used."""
    items = [declared("flask", ">=3"), locked("flask", "==3.0.3")]
    assert version_certainty(items, "python") == ("exact", "lockfile", "3.0.3")


# --- Docker images (M6) -----------------------------------------------------------------------

DIGEST = "sha256:" + "ab" * 32


def image(
    name: str,
    tags: list[str],
    tag: str = "",
    ref: str = "",
    project_id: str = "python:.",
    scope: str = "runtime",
) -> Evidence:
    """An image clue from a Dockerfile or Compose file."""
    return Evidence(
        kind="infrastructure",
        raw_name=name,
        version_spec=tag,
        file_path="Dockerfile",
        line=1,
        line_text=f"FROM {name}",
        project_id=project_id,
        scope=scope,
        tags=tags,
        ref=ref,
        ecosystem="docker",
    )


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Postgres", "postgres"),
        ("docker.io/library/redis", "redis"),
        ("index.docker.io/library/redis", "redis"),
        ("registry-1.docker.io/bitnami/redis", "bitnami/redis"),
        ("library/nginx", "nginx"),
        ("ghcr.io/Org/App", "ghcr.io/org/app"),
        ("localhost:5000/app", "localhost:5000/app"),
    ],
)
def test_normalize_image_name(raw: str, normalized: str) -> None:
    """Images: lowercase; Docker Hub's 'docker.io/' and 'library/' removed (spec 5.10)."""
    assert normalize_image_name(raw) == normalized
    assert normalize_name(raw, "docker") == normalized


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([image("a", ["image-digest"], "1", DIGEST)], ("exact", "image digest", DIGEST)),
        ([image("a", ["image-tag"], "1")], ("constrained", "image tag", None)),
        ([image("a", ["image-latest"], "latest")], ("unbounded", "latest tag", None)),
        ([image("a", ["image-untagged"])], ("unbounded", "no tag", None)),
        ([image("a", ["env-var"])], ("unknown", "unable to determine", None)),
        (
            [image("a", ["image-tag"], "1"), image("a", ["image-digest"], "1", DIGEST)],
            ("exact", "image digest", DIGEST),
        ),
        (
            [image("a", ["env-var"]), image("a", ["image-latest"], "latest")],
            ("unbounded", "latest tag", None),
        ),
    ],
)
def test_image_version_certainty(items: list[Evidence], expected: tuple) -> None:
    """Digest exact > tag constrained > latest/no tag unbounded > variable unknown."""
    assert version_certainty(items, "docker") == expected


def test_images_are_infrastructure_rows() -> None:
    """Spellings of one image merge; status 'Declared (infrastructure)', no import note."""
    found = reconcile(
        [
            image("redis", ["image-tag"], "7"),
            image("docker.io/library/redis", ["image-tag"], "7.2", scope="build"),
        ]
    )
    assert len(found) == 1
    row = found[0]
    assert (row.name, row.ecosystem, row.status, row.notes) == (
        "redis",
        "docker",
        STATUS_INFRASTRUCTURE,
        [],
    )
    assert (row.declared_specs, row.scopes, len(row.evidence)) == (
        ["7", "7.2"],
        ["build", "runtime"],
        2,
    )


def test_same_name_in_two_ecosystems_stays_two_rows() -> None:
    """The 'redis' Python package and the 'redis' image are different dependencies; so are a
    Node package installed by a Dockerfile and the Python project's own packages."""
    pip_installed = declared("redis", ">=5")
    npm_installed = declared("pm2", "5")
    npm_installed.ecosystem = "node"
    found = reconcile([pip_installed, image("redis", ["image-tag"], "7"), npm_installed])
    assert [(row.name, row.ecosystem) for row in found] == [
        ("pm2", "node"),
        ("redis", "docker"),
        ("redis", "python"),
    ]
    assert [row.project_id for row in found] == ["python:."] * 3


def test_repo_level_infrastructure_group_is_docker() -> None:
    """Clues of the 'infrastructure:.' group without their own ecosystem count as docker."""
    item = image("nginx", ["image-latest"], "latest", project_id="infrastructure:.")
    item.ecosystem = ""
    assert [(row.ecosystem, row.status) for row in reconcile([item])] == [
        ("docker", STATUS_INFRASTRUCTURE)
    ]


def test_images_are_not_counted_as_transitive() -> None:
    """Images are declared clues, so they never add to the transitive count."""
    assert transitive_counts([image("a", ["image-tag"], "1")]) == {}


# --- imports (M7a) ----------------------------------------------------------------------------


def imported(name: str, tags: list[str] | None = None, project_id: str = "python:.") -> Evidence:
    """An import found in source code."""
    return Evidence(
        kind="observed",
        raw_name=name,
        version_spec="",
        file_path="app.py",
        line=3,
        line_text=f"import {name}",
        project_id=project_id,
        scope="",
        tags=tags or [],
        location=name,
    )


def test_an_import_with_the_exact_name_makes_it_declared_and_observed() -> None:
    """'import Flask_Login' normalizes to flask-login; both clues stay on the row."""
    rows = reconcile([declared("flask-login"), imported("flask_login")], {"python:."})
    assert [(r.name, r.status, r.observed, r.notes) for r in rows] == [
        ("flask-login", STATUS_DECLARED_OBSERVED, True, [])
    ]
    assert [item.kind for item in rows[0].evidence] == ["declared", "observed"]


def test_type_only_and_optional_imports_count_as_observed() -> None:
    """Only dynamic imports are held back; the other tags still mean the code uses it."""
    for tags in (["type-only"], ["optional"], ["test"], ["regex-fallback"]):
        row = reconcile([declared("a"), imported("a", tags)], {"python:."})[0]
        assert row.status == STATUS_DECLARED_OBSERVED


def test_dynamic_only_import_stays_unable_to_determine() -> None:
    """Spec 5.10 rule 5 (owner decision): observed, but status unchanged, with a note."""
    row = reconcile([declared("yaml"), imported("yaml", ["dynamic"])], {"python:."})[0]
    assert (row.status, row.observed, row.notes) == (STATUS_UNABLE, True, [NOTE_DYNAMIC_ONLY])


def test_not_found_note_depends_on_whether_the_project_was_scanned() -> None:
    """Scanned project: 'no import with this exact name'; otherwise 'not analyzed'. A Node
    package a Dockerfile installs in a scanned Python project was not looked for."""
    assert reconcile([declared("a")], {"python:."})[0].notes == [NOTE_NOT_FOUND["python"]]
    node_row = reconcile([node_declared("a", "^1")], {NODE})[0]
    assert node_row.notes == [NOTE_NOT_FOUND["node"]]
    assert reconcile([declared("a")])[0].notes == [NOTE_NO_IMPORTS]
    npm = declared("pm2")
    npm.ecosystem = "node"
    assert reconcile([npm], {"python:."})[0].notes == [NOTE_NO_IMPORTS]


def test_imports_without_a_declaration_are_only_counted() -> None:
    """Rule 4 waits for M8's filters: no row; counted once per project and name; never as
    transitive (a name only imported is not a dependency of a dependency)."""
    evidence = [
        declared("flask"),
        imported("os"),
        imported("os"),
        imported("os", project_id="python:api"),
        imported("six"),
        locked("six", "1.16.0"),
    ]
    assert [row.name for row in reconcile(evidence, {"python:."})] == ["flask"]
    assert unmatched_imports(evidence) == 3
    assert transitive_counts(evidence) == {"python:.": 1}  # six is in the lockfile


def test_node_builtin_imports() -> None:
    """'fs' (tag builtin) is not an unmatched import; a declared 'events' polyfill package is
    still observed by 'require("events")'."""
    fs = imported("fs", ["builtin"], project_id=NODE)
    events = imported("events", ["builtin"], project_id=NODE)
    rows = reconcile([fs, events, node_declared("events", "^3.3.0")], {NODE})
    assert [(row.name, row.status) for row in rows] == [("events", STATUS_DECLARED_OBSERVED)]
    assert unmatched_imports([fs, events]) == 0
