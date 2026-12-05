"""Tests for import-name mapping (spec 5.9): stdlib, local modules, import map, namespaces."""

import pytest

from analyzer.github_client import Tree, TreeEntry
from analyzer.mapping import (
    import_map,
    local_modules,
    map_import,
    map_imports,
    namespace_parts,
    script_folders,
    stdlib_names,
)
from analyzer.models import Evidence, Project
from analyzer.parsers.python_pyproject import project_name
from analyzer.parsers.python_setup import setup_cfg_name, setup_py_name
from analyzer.scanners.python_imports import find_imports


def imported(
    name: str,
    location: str = "",
    project_id: str = "python:.",
    file_path: str = "app.py",
    tags: list[str] | None = None,
) -> Evidence:
    """An observed import ('import name' or the full module in location)."""
    return Evidence(
        kind="observed",
        raw_name=name,
        version_spec="",
        file_path=file_path,
        line=1,
        line_text="",
        project_id=project_id,
        scope="",
        tags=tags or [],
        location=location or name,
    )


def declared(name: str, project_id: str = "python:.", tags: list[str] | None = None) -> Evidence:
    """A declared package."""
    return Evidence(
        kind="declared",
        raw_name=name,
        version_spec="",
        file_path="requirements.txt",
        line=1,
        line_text=name,
        project_id=project_id,
        scope="runtime",
        tags=tags or [],
    )


def tree(*paths: str) -> Tree:
    """A file list."""
    return Tree([TreeEntry(path, "blob", 10) for path in paths], False)


PY = Project(id="python:.", path=".", ecosystem="python")


# --- data ---------------------------------------------------------------------------------------


def test_import_map_loads_single_names_and_lists() -> None:
    """A single package becomes a one-item list; lists stay; node has no entries yet."""
    data = import_map()
    assert data.packages["python"]["yaml"] == ["pyyaml"]
    assert data.packages["python"]["psycopg2"] == ["psycopg2", "psycopg2-binary"]
    assert data.packages["node"] == {}
    assert len(data.packages["python"]) >= 100


def test_stdlib_names() -> None:
    """The running Python's standard library, plus __future__, Python 2's names, _typeshed."""
    assert {"os", "json", "__future__", "typing", "StringIO", "urllib2", "_typeshed"} <= (
        stdlib_names()
    )
    assert "requests" not in stdlib_names()


@pytest.mark.parametrize(
    ("module", "parts"),
    [
        ("google.cloud.storage", 3),
        ("google.cloud", 3),
        ("google.auth", 2),
        ("azure.identity", 2),
        ("azure.mgmt.compute.models", 3),
        ("requests", None),
    ],
)
def test_namespace_parts(module: str, parts: int | None) -> None:
    """The longest namespace prefix decides how many parts make the package name."""
    assert namespace_parts(module) == parts


# --- matching -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "ecosystem", "declared_names", "expected"),
    [
        (imported("Flask_Login"), "python", {"flask-login"}, ("flask-login", "exact")),
        (imported("foo_bar"), "node", {"foo-bar"}, ("foo-bar", "swap")),
        (imported("foo-bar"), "node", {"foo_bar"}, ("foo_bar", "swap")),
        (imported("yaml"), "python", set(), ("pyyaml", "import map")),
        (imported("PIL", "PIL.Image"), "python", set(), ("pillow", "import map")),
        (
            imported("psycopg2"),
            "python",
            {"psycopg2-binary"},
            ("psycopg2-binary", "import map"),  # the declared candidate
        ),
        (imported("cv2"), "python", set(), ("opencv-python", "import map")),  # first by default
        (
            imported("google", "google.protobuf.message"),
            "python",
            set(),
            ("protobuf", "import map"),  # the longest key: google.protobuf
        ),
        (
            imported("google", "google.cloud.storage.blob"),
            "python",
            set(),
            ("google-cloud-storage", "namespace"),
        ),
        (imported("azure", "azure.identity"), "python", set(), ("azure-identity", "namespace")),
        (imported("google", "google.cloud"), "python", set(), ("google", "unmapped")),  # too short
        (imported("requests"), "python", set(), ("requests", "unmapped")),
        (imported("lodash", "lodash/fp"), "node", set(), ("lodash", "unmapped")),
    ],
)
def test_map_import(
    item: Evidence, ecosystem: str, declared_names: set[str], expected: tuple[str, str]
) -> None:
    """exact → swap → import map (the declared candidate, else the first) → namespace →
    unmapped."""
    assert map_import(item, ecosystem, declared_names) == expected


def test_exact_name_is_tried_before_the_import_map() -> None:
    """A project declaring 'attr' (an unrelated old package) gets attr, not attrs."""
    assert map_import(imported("attr"), "python", {"attr"}) == ("attr", "exact")


# --- the project's own code ---------------------------------------------------------------------


def test_python_local_modules() -> None:
    """Top-level folders with Python files, top-level .py files, the src layout ('src' itself
    too) and the project's own name; folders without .py files and other projects' files
    don't count."""
    project = Project(id="python:api", path="api", ecosystem="python", info={"name": "My_Api"})
    found = local_modules(
        project,
        [
            "api/app/__init__.py",
            "api/app/routes.py",
            "api/settings.py",
            "api/src/core/models.py",
            "api/docs/index.md",
            "api/README.md",
            "web/views.py",
            "apiclient/x.py",
        ],
    )
    assert found.top_level == {"app", "settings", "src", "core"}
    assert found.own_name == "my-api"


def test_node_local_modules_are_folders_only() -> None:
    """'components/Button' (baseUrl imports) is local; 'src/axios.ts' is usually a wrapper
    around the real package, so a single file never counts; folders without JS don't count."""
    project = Project(id="node:web", path="web", ecosystem="node", info={"name": "@acme/Web"})
    found = local_modules(
        project,
        [
            "web/src/components/Button.tsx",
            "web/src/axios.ts",
            "web/utils/index.js",
            "web/assets/logo.svg",
            "web/index.js",
        ],
    )
    assert found.top_level == {"src", "components", "utils"}
    assert found.own_name == "@acme/web"
    assert found.script_folders == {}


def test_script_folders() -> None:
    """In a folder without __init__.py, a sibling module or package is found by its name; in
    a package (Django's 'proj/celery.py') it is not."""
    folders = script_folders(
        [
            "notebooks/helpers.py",
            "notebooks/tools/__init__.py",
            "notebooks/explore.ipynb",
            "proj/__init__.py",
            "proj/celery.py",
            "proj/sub/__init__.py",
            "__init__.py",
        ]
    )
    assert folders == {"notebooks": {"helpers", "tools"}}


def test_map_imports_drops_local_tags_stdlib_and_matches() -> None:
    """Local imports are dropped and counted; stdlib is tagged and kept; packages are matched
    against what the same project declares (constraints are not declarations)."""
    projects = [PY, Project(id="python:svc", path="svc", ecosystem="python")]
    files = tree("mypkg/__init__.py", "notebooks/helpers.py", "svc/main.py")
    evidence = [
        declared("pyyaml"),
        declared("psycopg2-binary", project_id="python:svc"),
        declared("ujson", tags=["constraint"]),
        imported("yaml"),
        imported("mypkg", "mypkg.models"),
        imported("helpers", file_path="notebooks/explore.ipynb"),
        imported("os", "os.path"),
        imported("psycopg2"),
        imported("psycopg2", project_id="python:svc", file_path="svc/main.py"),
        imported("ujson"),
        imported("orphan", project_id="python:gone"),
    ]
    result = map_imports(evidence, projects, files)
    assert result.local_imports == 2
    found = [
        (item.project_id, item.raw_name, item.package, item.mapping, item.tags)
        for item in result.evidence
        if item.kind == "observed"
    ]
    assert found == [
        ("python:.", "yaml", "pyyaml", "import map", []),
        ("python:.", "os", "os", "unmapped", ["stdlib"]),
        ("python:.", "psycopg2", "psycopg2", "import map", []),
        ("python:svc", "psycopg2", "psycopg2-binary", "import map", []),
        ("python:.", "ujson", "ujson", "unmapped", []),
        ("python:gone", "orphan", "orphan", "unmapped", []),  # unknown project: not local
    ]
    assert len(result.evidence) == len(evidence) - 2


def test_map_imports_for_node_projects_and_docker_installs() -> None:
    """A Node project's own name is local; an 'npm install' in a Dockerfile (ecosystem node)
    counts as a declaration of its project."""
    web = Project(id="node:web", path="web", ecosystem="node", info={"name": "web"})
    install = declared("Left_Pad", project_id="node:web")
    install.ecosystem = "node"
    evidence = [
        install,
        imported("left-pad", project_id="node:web", file_path="web/a.js"),
        imported("web", project_id="node:web", file_path="web/a.js"),
    ]
    result = map_imports(evidence, [web], tree("web/a.js"))
    assert result.local_imports == 1
    assert [(i.package, i.mapping) for i in result.evidence if i.kind == "observed"] == [
        ("left_pad", "swap")
    ]


# --- the scanner and project names --------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "modules"),
    [
        (
            "from google.cloud import storage, bigquery",
            ["google.cloud.storage", "google.cloud.bigquery"],
        ),
        ("from google.cloud.storage import Client", ["google.cloud.storage"]),
        ("from google.cloud import *", ["google.cloud"]),
        ("from azure import identity", ["azure.identity"]),
        ("from yaml import safe_load", ["yaml"]),
    ],
)
def test_namespace_from_imports_name_the_package(code: str, modules: list[str]) -> None:
    """'from google.cloud import storage' imports the package google.cloud.storage."""
    found = find_imports(code)
    assert found is not None
    assert [hit.module for hit in found[0]] == modules


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ('[project]\nname = " my-app "\n', "my-app"),
        ('[tool.poetry]\nname = "poetry-app"\n', "poetry-app"),
        ('[project]\nname = ""\n[tool.poetry]\nname = "second"\n', "second"),
        ("[project]\nversion = '1'\n", None),
        ("not = [toml", None),
    ],
)
def test_pyproject_project_name(text: str, name: str | None) -> None:
    """[project].name, else [tool.poetry].name."""
    assert project_name(text) == name


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("from setuptools import setup\nsetup(name='legacy')\n", "legacy"),
        ("NAME = 'via-var'\nsetup(name=NAME)\n", "via-var"),
        ("setup(name=read_name())\n", None),
        ("setup(version='1')\n", None),
        ("setup(name=['x'])\n", None),
        ("print('no setup call')\n", None),
        ("def broken(:\n", None),
    ],
)
def test_setup_py_name(text: str, name: str | None) -> None:
    """name= written literally or as a simple variable; anything else gives no name."""
    assert setup_py_name(text) == name


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("[metadata]\nname = cfg-app\n", "cfg-app"),
        ("[metadata]\nversion = 1\n", None),
        ("[options]\nzip_safe = false\n", None),
        ("no section header", None),
    ],
)
def test_setup_cfg_name(text: str, name: str | None) -> None:
    """[metadata] name."""
    assert setup_cfg_name(text) == name


def test_other_packages_of_the_repository_are_tagged_workspace() -> None:
    """Importing another project's own name (a workspace member) tags it 'workspace'; it is
    still matched, so a declared 'workspace:*' link is confirmed."""
    web = Project(id="node:web", path="web", ecosystem="node", info={"name": "web"})
    ui = Project(id="node:ui", path="ui", ecosystem="node", info={"name": "@acme/UI"})
    docs = Project(id="python:docs", path="docs", ecosystem="python", info={"name": "docs"})
    evidence = [
        imported("@acme/ui", project_id="node:web", file_path="web/a.js"),
        imported("web", project_id="python:docs", file_path="docs/conf.py"),
    ]
    result = map_imports(evidence, [web, ui, docs], tree("web/a.js", "docs/conf.py"))
    assert [(item.tags, item.package) for item in result.evidence] == [
        (["workspace"], "@acme/ui"),
        ([], "web"),  # a Node project's name means nothing to Python code
    ]
