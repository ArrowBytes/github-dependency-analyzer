"""Tests for name normalization and the reconciler (spec 5.9-5.10)."""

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
    NOTE_FROM_LOCKFILE,
    NOTE_MAPPING_UNCERTAIN,
    NOTE_NO_IMPORTS,
    NOTE_NOT_FOUND,
    NOTE_NOT_PROOF,
    NOTE_WORKSPACE,
    STATUS_CONFLICTING,
    STATUS_DECLARED_NOT_OBSERVED,
    STATUS_DECLARED_OBSERVED,
    STATUS_INFRASTRUCTURE,
    STATUS_OBSERVED_NOT_DECLARED,
    STATUS_UNABLE,
    exact_pin,
    reconcile,
    transitive_counts,
    uncertain_mappings,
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
        ([locked("x", "")], ("unknown", "not declared", None)),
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
    scanned = reconcile([declared("a")], {"python:."})[0]
    assert (scanned.status, scanned.notes) == (
        STATUS_DECLARED_NOT_OBSERVED,
        [NOTE_NOT_FOUND["python"], NOTE_NOT_PROOF],
    )
    node_row = reconcile([node_declared("a", "^1")], {NODE})[0]
    assert node_row.notes == [NOTE_NOT_FOUND["node"], NOTE_NOT_PROOF]
    not_scanned = reconcile([declared("a")])[0]
    assert (not_scanned.status, not_scanned.notes) == (STATUS_UNABLE, [NOTE_NO_IMPORTS])
    npm = declared("pm2")
    npm.ecosystem = "node"
    assert reconcile([npm], {"python:."})[0].notes == [NOTE_NO_IMPORTS]


def test_imports_without_a_declaration_become_rows() -> None:
    """Rule 4: an imported name no project declares is 'Observed but not declared'; stdlib
    imports give no row; a lockfile name the code imports is no longer transitive, and its
    lockfile version is still used."""
    evidence = [
        declared("flask"),
        imported("os", ["stdlib"]),
        imported("six"),
        imported("six", project_id="python:api"),
        locked("six", "==1.16.0"),
        locked("idna", "3.7"),
    ]
    rows = reconcile(evidence, {"python:.", "python:api"})
    assert [(r.project_id, r.name, r.status) for r in rows] == [
        ("python:.", "flask", STATUS_DECLARED_NOT_OBSERVED),
        ("python:.", "six", STATUS_OBSERVED_NOT_DECLARED),
        ("python:api", "six", STATUS_OBSERVED_NOT_DECLARED),
    ]
    six = rows[1]
    assert (six.scopes, six.observed, six.declared_specs) == (["runtime (inferred)"], True, [])
    assert (six.version_certainty, six.version_source, six.resolved_version) == (
        "exact",
        "lockfile",
        "1.16.0",
    )
    assert six.notes == [NOTE_MAPPING_UNCERTAIN, NOTE_FROM_LOCKFILE]
    assert uncertain_mappings(evidence) == 2
    assert transitive_counts(evidence) == {"python:.": 1}  # idna only


def test_node_builtin_imports() -> None:
    """'fs' (tag builtin) is not an unmatched import; a declared 'events' polyfill package is
    still observed by 'require("events")'."""
    fs = imported("fs", ["builtin"], project_id=NODE)
    events = imported("events", ["builtin"], project_id=NODE)
    rows = reconcile([fs, events, node_declared("events", "^3.3.0")], {NODE})
    assert [(row.name, row.status) for row in rows] == [("events", STATUS_DECLARED_OBSERVED)]
    assert uncertain_mappings([fs, events]) == 0


# --- M8: mapped imports, rule 4 rows and type definitions ---------------------------------------


def mapped(name: str, package: str, how: str, **changes) -> Evidence:
    """An import already matched by mapping.py."""
    item = imported(name, **changes)
    item.package, item.mapping = package, how
    return item


def test_imports_group_under_their_matched_package() -> None:
    """'import yaml' (matched to pyyaml) confirms the declared pyyaml; the note says how."""
    rows = reconcile([declared("PyYAML"), mapped("yaml", "pyyaml", "import map")], {"python:."})
    assert [(r.name, r.status, r.notes) for r in rows] == [
        (
            "pyyaml",
            STATUS_DECLARED_OBSERVED,
            ["Imported as 'yaml' (matched by data/import_map.yaml)."],
        )
    ]


def test_undeclared_import_scopes_and_dynamic_only() -> None:
    """Imported only by test files → scope 'test'; only dynamically → 'Unable to determine';
    a known mapping is not 'uncertain'; a swap is named in the notes."""
    test_only = mapped("mock", "mock", "unmapped")
    test_only.scope = "test"
    lazy = mapped("plugin", "plugin", "unmapped", tags=["dynamic"])
    swapped = mapped("foo_bar", "foo-bar", "swap", project_id=NODE)
    rows = {r.name: r for r in reconcile([test_only, lazy, swapped])}
    assert (rows["mock"].scopes, rows["mock"].status) == (["test"], STATUS_OBSERVED_NOT_DECLARED)
    assert rows["plugin"].status == STATUS_UNABLE
    assert rows["plugin"].notes == [NOTE_DYNAMIC_ONLY, NOTE_MAPPING_UNCERTAIN]
    assert rows["foo-bar"].notes == ["Imported as 'foo_bar' (matched by '_'/'-' swapped)."]
    assert uncertain_mappings([test_only, lazy, swapped]) == 2


def test_stdlib_and_builtin_imports_give_no_row_and_are_not_transitive() -> None:
    """'typing' imported (stdlib) and listed in a lockfile is still just a transitive name."""
    evidence = [imported("typing", ["stdlib"]), locked("typing", "==3.7.4")]
    assert reconcile(evidence) == []
    assert transitive_counts(evidence) == {"python:.": 1}
    assert uncertain_mappings(evidence) == 0


@pytest.mark.parametrize(
    ("declaration", "imports", "base"),
    [
        (
            node_declared("@types/react"),
            [mapped("react", "react", "exact", project_id=NODE)],
            "react",
        ),
        (
            node_declared("@types/babel__core"),
            [mapped("@babel/core", "@babel/core", "unmapped", project_id=NODE)],
            "@babel/core",
        ),
        (
            node_declared("@types/node"),
            [mapped("fs", "fs", "unmapped", tags=["builtin"], project_id=NODE)],
            "node",
        ),
        (declared("types-requests"), [mapped("requests", "requests", "unmapped")], "requests"),
        (declared("types-PyYAML"), [mapped("yaml", "pyyaml", "import map")], "pyyaml"),
        (declared("pandas-stubs"), [mapped("pandas", "pandas", "unmapped")], "pandas"),
    ],
)
def test_type_definitions_count_as_used_when_their_package_is_imported(
    declaration: Evidence, imports: list[Evidence], base: str
) -> None:
    """@types/x, types-x and x-stubs are 'Declared and observed' when x is imported
    (@types/node when a Node module is)."""
    rows = reconcile([declaration, *imports], {NODE, "python:."})
    row = next(r for r in rows if r.name == normalize_name(declaration.raw_name, r.ecosystem))
    assert (row.status, row.observed) == (STATUS_DECLARED_OBSERVED, True)
    assert (
        row.notes[-1] == f"Type definitions for '{base}', which is imported, so they count as used."
    )


def test_type_definitions_without_the_import() -> None:
    """@types/lodash with no lodash import, or with only a dynamic one, is not observed."""
    lazy = mapped("lodash", "lodash", "exact", tags=["dynamic"], project_id=NODE)
    rows = reconcile([node_declared("@types/lodash"), node_declared("lodash"), lazy], {NODE})
    types_row = next(r for r in rows if r.name == "@types/lodash")
    assert (types_row.status, types_row.observed) == (STATUS_DECLARED_NOT_OBSERVED, False)
    assert types_row.notes[-1] == (
        "Commonly used without being imported (a type-definition package)."
    )


def test_imports_of_the_repositorys_own_packages() -> None:
    """An undeclared import of another package of this repository gives no row; a declared
    one confirms the declaration."""
    vite = mapped("vite", "vite", "unmapped", tags=["workspace"], project_id=NODE)
    ui = mapped("ui", "ui", "exact", tags=["workspace"], project_id=NODE)
    rows = reconcile([vite, ui, node_declared("ui", "workspace:*", tags=["workspace"])], {NODE})
    assert [(r.name, r.status) for r in rows] == [("ui", STATUS_DECLARED_OBSERVED)]
    assert uncertain_mappings([vite]) == 0


# --- M9: the full decision table ------------------------------------------------------------

SCANNED = {"python:.", NODE}


@pytest.mark.parametrize(
    ("evidence", "scanned", "status", "observed"),
    [
        # rule 1: a conflict wins, and 'observed' is still kept
        ([declared("a", "==1.0"), declared("a", "==2.0", line=2), imported("a")], SCANNED,
         STATUS_CONFLICTING, True),
        ([declared("a", "==1.0"), declared("a", "==2.0", line=2)], SCANNED, STATUS_CONFLICTING,
         False),
        # rule 2: declared and observed (import, script, used types)
        ([declared("a", "==1.0"), imported("a")], SCANNED, STATUS_DECLARED_OBSERVED, True),
        ([node_declared("jest", "^29"), script("jest", "test")], SCANNED,
         STATUS_DECLARED_OBSERVED, True),
        # rule 3: declared, not observed, source scanned
        ([declared("a", "==1.0")], SCANNED, STATUS_DECLARED_NOT_OBSERVED, False),
        # rule 4: observed, not declared
        ([imported("a")], SCANNED, STATUS_OBSERVED_NOT_DECLARED, True),
        # rule 5: imports not analyzed / only a dynamic import
        ([declared("a", "==1.0")], set(), STATUS_UNABLE, False),
        ([declared("a", "==1.0"), imported("a", ["dynamic"])], SCANNED, STATUS_UNABLE, True),
        ([imported("a", ["dynamic"])], SCANNED, STATUS_UNABLE, True),
        # images: infrastructure, unless two digests conflict
        ([image("redis", ["image-tag"], "7")], SCANNED, STATUS_INFRASTRUCTURE, False),
        ([image("redis", ["image-digest"], ref="sha256:aa"),
          image("redis", ["image-digest"], ref="sha256:bb")], SCANNED, STATUS_CONFLICTING, False),
    ],
    ids=["conflict+import", "conflict", "import", "script", "not observed", "undeclared",
         "not scanned", "dynamic", "undeclared dynamic", "image", "image digests"],
)  # fmt: skip
def test_status_table(evidence: list[Evidence], scanned: set[str], status: str, observed: bool):
    """Spec 5.10's status table, first match wins."""
    row = reconcile(evidence, scanned)[0]
    assert (row.status, row.observed) == (status, observed)


def test_a_conflict_sets_certainty_and_lists_the_sentences() -> None:
    """Certainty 'conflicting' (first rule), no resolved version, Low confidence, and one
    sentence per conflict."""
    row = reconcile([declared("a", "==1.0"), locked("a", "==1.1"), imported("a")], SCANNED)[0]
    assert (row.version_certainty, row.version_source, row.resolved_version) == (
        "conflicting",
        "conflict",
        None,
    )
    assert row.conflicts == [
        "requirements.txt line 1 has version 1.0, but Pipfile.lock line 1 has version 1.1."
    ]
    assert (row.confidence, row.confidence_score) == ("Low", 49)


def test_confidence_category_and_purpose_are_filled_in() -> None:
    """Every row gets level, score, points, the sentence, category and purpose."""
    rows = reconcile(
        [declared("Django", "==5.1"), locked("django", "==5.1"), imported("django")], SCANNED
    )
    row = rows[0]
    assert (row.confidence, row.confidence_score, row.category, row.purpose) == (
        "High",
        100,
        "framework",
        "runtime framework",
    )
    assert row.confidence_points == {"declared": 30, "lockfile": 30, "imported": 30,
                                     "consistent": 10}  # fmt: skip
    assert row.confidence_breakdown.startswith("High 100 = declared 30")


def test_undeclared_unmapped_import_is_category_unknown() -> None:
    """Rule 4 with no mapping rule → category 'unknown', Low."""
    row = reconcile([mapped("foo", "foo", "unmapped")], SCANNED)[0]
    assert (row.category, row.purpose, row.confidence) == (
        "unknown",
        "runtime (inferred) unknown",
        "Low",
    )
    known = reconcile([mapped("yaml", "pyyaml", "import map")], SCANNED)[0]
    assert known.category == "library"


@pytest.mark.parametrize(
    ("evidence", "note"),
    [
        ([declared("ruff", ">=0.6", scope="dev")], "tool or plugin"),
        ([declared("pytest-cov", ">=5", scope="test")], "tool or plugin"),
        ([node_declared("@types/lodash", "^4")], "type-definition package"),
        ([node_declared("react", "^18", scope="peer")], "peer dependency"),
        ([node_declared("react", "^18", tags=["peer"], scope="optional")], "peer dependency"),
    ],
)
def test_used_without_import_note(evidence: list[Evidence], note: str) -> None:
    """Tools, plugins, type definitions and peers that are not observed get the note."""
    row = reconcile(evidence, SCANNED)[0]
    assert row.notes[-1] == f"Commonly used without being imported (a {note})."


def test_no_used_without_import_note_when_observed_or_a_library() -> None:
    """An imported tool, or a plain library, gets no such note."""
    used = reconcile([declared("pytest", ">=8"), imported("pytest")], SCANNED)[0]
    library = reconcile([declared("requests", ">=2")], SCANNED)[0]
    for row in (used, library):
        assert not any(note.startswith("Commonly used") for note in row.notes)


def test_workspace_package_note_and_low_confidence() -> None:
    """A workspace link has no version evidence: Low, with a note saying why."""
    row = reconcile([node_declared("ui", "", tags=["workspace"]), imported("ui", project_id=NODE)],
                    SCANNED)[0]  # fmt: skip
    assert (row.version_certainty, row.confidence) == ("unknown", "Low")
    assert NOTE_WORKSPACE in row.notes


def test_images_have_categories_and_confidence() -> None:
    """A digest image is High; a Compose service image is 'service'."""
    digest = image("python", ["image-digest"], ref="sha256:aa", scope="build")
    service = image("postgres", ["image-tag", "service"], "16")
    service.source_type = "compose"
    rows = {row.name: row for row in reconcile([digest, service])}
    assert (rows["python"].confidence, rows["python"].purpose) == ("High", "build container image")
    assert (rows["postgres"].confidence, rows["postgres"].purpose) == ("Medium", "runtime service")
