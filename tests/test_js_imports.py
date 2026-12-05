"""Tests for the JavaScript/TypeScript import scanner and the tsconfig alias reader."""

import json
from pathlib import Path

import pytest

from analyzer.github_client import Downloads, Tree, TreeEntry
from analyzer.models import Evidence, Project
from analyzer.scanners.common import ScanResult
from analyzer.scanners.js_imports import (
    is_alias,
    package_of,
    scan_js_file,
    strip_comments,
)
from analyzer.scanners.tsconfig import alias_patterns, read_config

SAMPLES = Path(__file__).parent / "fixtures" / "sources" / "js"
PROJECT = Project(id="node:.", path=".", ecosystem="node", has_manifest=True)


def scan(name: str, aliases: tuple[str, ...] = (), is_test: bool = False) -> ScanResult:
    """Scan one sample file."""
    return scan_js_file(name, (SAMPLES / name).read_text(), PROJECT, is_test, aliases)


def hits(evidence: list[Evidence]) -> list[tuple]:
    """(line, package, specifier, tags) of each clue."""
    return [(item.line, item.raw_name, item.location, item.tags) for item in evidence]


# --- the scanner --------------------------------------------------------------------------------


def test_sample_finds_every_import_form() -> None:
    """import / export … from, side-effect imports, require, import(), TypeScript's
    'import x = require()', type-only imports; local, aliased and URL specifiers skipped;
    Node built-ins kept with the tag 'builtin'."""
    assert hits(scan("sample.ts").evidence) == [
        (2, "react", "react", []),
        (3, "path", "path", ["builtin"]),
        (4, "express", "express", ["type-only"]),
        (5, "flow-thing", "flow-thing", ["type-only"]),
        (9, "lodash", "lodash/fp", []),
        (11, "polyfill-lib", "polyfill-lib", []),
        (12, "@scope/pkg", "@scope/pkg/deep/path", []),
        (13, "helper-lib", "helper-lib", []),
        (14, "shapes", "shapes", ["type-only"]),
        (15, "cjs-config", "cjs-config", []),
        (17, "events", "events", ["builtin"]),
        (18, "lazy-chunk", "lazy-chunk", ["dynamic"]),
        (19, "template-literal", "template-literal", []),
        (29, "vite-asset", "vite-asset?url", []),
    ]


def test_tricky_comments_strings_regexes_and_templates() -> None:
    """'//' inside a string or a regex is not a comment; imports inside template literals
    (also nested ones) are found; 'obj.require' and 'myrequire' are not require; an unclosed
    string ends at its line. Known limit: a require written inside a string is still read."""
    result = scan("tricky.js")
    assert hits(result.evidence) == [
        (4, "after-url", "after-url", []),
        (5, "after-escaped-quote", "after-escaped-quote", []),
        (6, "after-regex", "after-regex", []),
        (7, "after-class", "after-class", []),
        (8, "after-division", "after-division", []),
        (9, "in-template", "in-template", []),
        (9, "nested-dynamic", "nested-dynamic", ["dynamic"]),
        (10, "after-template", "after-template", []),
        (15, "inside-string", "inside-string", []),  # known limit (see docstring)
        (17, "after-unclosed", "after-unclosed", []),
    ]
    assert result.unknown_dynamic == 2
    assert [issue.code for issue in result.issues] == ["DYNAMIC_IMPORT_UNKNOWN"]
    assert "(line 11, line 12)" in result.issues[0].message


def test_evidence_fields_and_test_files() -> None:
    """kind observed, the original line text (comments kept), source type js-import."""
    item = scan("sample.ts", is_test=True).evidence[0]
    assert (item.kind, item.source_type, item.line_text) == (
        "observed",
        "js-import",
        'import React, { useState } from "react";',
    )
    assert (item.scope, item.tags) == ("test", ["test"])


def test_aliases_from_tsconfig_are_skipped() -> None:
    """With '@scope/*' as an alias, '@scope/pkg/deep/path' is the project's own file."""
    names = [item.raw_name for item in scan("sample.ts", aliases=("@scope/*",)).evidence]
    assert "@scope/pkg" not in names


def test_strip_comments_keeps_positions() -> None:
    """Same length and same line breaks; comments become spaces."""
    text = "a; // x\n/* y\nz */ b;\nunfinished /* comment"
    stripped = strip_comments(text)
    assert len(stripped) == len(text)
    assert stripped.split("\n") == [
        "a;" + " " * 5,
        " " * 4,
        " " * 5 + "b;",
        "unfinished" + " " * 11,
    ]


@pytest.mark.parametrize(
    "text",
    [
        "x = 'end\\",  # a backslash at the very end of a string
        "x = `never closed ${a",  # a template expression never closed
        "x = `never closed",
        "x = /never closed",
        "x = /a\\",
        "}",  # a stray closing brace
    ],
)
def test_strip_comments_survives_broken_code(text: str) -> None:
    """Broken code never crashes the comment remover or changes the text's length."""
    assert len(strip_comments(text)) == len(text)


@pytest.mark.parametrize(
    ("specifier", "package"),
    [
        ("react", "react"),
        ("react-dom/client", "react-dom"),
        ("@babel/core", "@babel/core"),
        ("@babel/core/lib/x", "@babel/core"),
        ("@scope", None),
        ("@scope/", None),
        ("./x", None),
        ("/x", None),
        ("~/x", None),
        ("#x", None),
        ("@/x", None),
        ("https://x.org/y", None),
        ("virtual:x", None),
        ("a!./b", None),
        ("pkg?raw", "pkg"),
        ("", None),
        (",", None),  # from "'import', 'unicorn'" in a list of strings
        ("${dep}", None),  # from generated code inside a template literal
        ("_", None),
        (").textContent =", None),
        ("@scope/${x}", None),
        ("Left.Pad_2~x", "Left.Pad_2~x"),
    ],
)
def test_package_of(specifier: str, package: str | None) -> None:
    """Specifier → npm package name, or None for things that are not packages."""
    assert package_of(specifier) == package


@pytest.mark.parametrize(
    ("specifier", "expected"),
    [
        ("@app/home", True),
        ("@app", False),
        ("utils", True),
        ("utils/x", False),
        ("icons/a.svg", True),
        ("icons/a.png", False),
    ],
)
def test_is_alias(specifier: str, expected: bool) -> None:
    """'@app/*' matches by prefix, 'utils' exactly, 'icons/*.svg' by prefix and suffix."""
    assert is_alias(specifier, ("@app/*", "utils", "icons/*.svg")) is expected


# --- tsconfig / jsconfig ------------------------------------------------------------------------


def test_read_config_accepts_comments_and_trailing_commas() -> None:
    """JSON with comments; '//' inside a string stays; a bare '*' key is ignored."""
    text = """{
      // comment
      "compilerOptions": {
        "baseUrl": "https://not-a-comment",
        "paths": {"@app/*": ["src/*"], "*": ["types/*"], "utils": ["src/u"],},
      },
      "extends": ["./base", "@tsconfig/node20/tsconfig.json"],
      "references": [{"path": "./app"}, {"path": "../lib/tsconfig.lib.json"}, "x", {}],
    }"""
    files = {"web/base.json", "web/app/tsconfig.json", "lib/tsconfig.lib.json"}
    config, issue = read_config("web/tsconfig.json", text, files)
    assert issue is None
    assert config.patterns == ["@app/*", "utils"]
    assert config.links == ["web/base.json", "web/app/tsconfig.json", "lib/tsconfig.lib.json"]


@pytest.mark.parametrize(
    ("text", "detail"),
    [("{broken", "could not be read"), ("[1]", "expected a JSON object")],
)
def test_read_config_problems(text: str, detail: str) -> None:
    """Unreadable config → TSCONFIG_UNREADABLE (info) and no aliases."""
    config, issue = read_config("tsconfig.json", text, set())
    assert config.patterns == []
    assert issue is not None
    assert (issue.code, issue.severity) == ("TSCONFIG_UNREADABLE", "info")
    assert detail in issue.message


@pytest.mark.parametrize(
    "data",
    [
        {"compilerOptions": "x"},
        {"compilerOptions": {"paths": ["x"]}},
        {"extends": 5, "references": "x"},
        {"extends": "./missing.json"},
    ],
)
def test_read_config_odd_shapes(data: dict) -> None:
    """Values of the wrong type, or links to files not in the repo, give nothing."""
    config, issue = read_config("tsconfig.json", json.dumps(data), set())
    assert (config.patterns, config.links, issue) == ([], [], None)


class FakeConfigs:
    """Serves config texts and records each download round."""

    def __init__(self, files: dict[str, str], failing: tuple[str, ...] = ()) -> None:
        """files maps path → text."""
        self.files = files
        self.failing = failing
        self.rounds: list[list[str]] = []

    @property
    def tree(self) -> Tree:
        """The file list."""
        return Tree([TreeEntry(path, "blob", 10) for path in sorted(self.files)], False)

    def download(self, entries: list[TreeEntry]) -> Downloads:
        """Like GitHubClient.download_files, without the network."""
        paths = [entry.path for entry in entries]
        self.rounds.append(paths)
        missed = [path for path in paths if path in self.failing]
        texts = {path: self.files[path] for path in paths if path not in missed}
        return Downloads(texts=texts, issues=[], missed=missed)


def node_project(path: str, sources: list[str]) -> Project:
    """A Node project with selected source files."""
    return Project(id=f"node:{path}", path=path, ecosystem="node", source_files=sources)


def test_alias_patterns_follow_extends_and_references_once() -> None:
    """Each config is downloaded once, round by round; loops are safe; patterns are collected
    per project from everything its own configs lead to."""
    fake = FakeConfigs(
        {
            "tsconfig.base.json": '{"compilerOptions": {"paths": {"@shared/*": []}}}',
            "web/tsconfig.json": '{"extends": "../tsconfig.base", "references": [{"path": "app"}]}',
            "web/app/tsconfig.json": '{"extends": "../tsconfig.json",'
            ' "compilerOptions": {"paths": {"@web/*": []}}}',
            "web/jsconfig.json": '{"compilerOptions": {"paths": {"~web": []}}}',
            "api/jsconfig.json": "{oops",
        }
    )
    projects = [
        node_project("web", ["web/a.ts"]),
        node_project("api", ["api/a.js"]),
        node_project("empty", []),  # no source files: its configs are not read
        Project(id="python:.", path=".", ecosystem="python", source_files=["a.py"]),
    ]
    result = alias_patterns(projects, fake.tree, fake.download)
    assert fake.rounds == [
        ["api/jsconfig.json", "web/jsconfig.json", "web/tsconfig.json"],
        ["tsconfig.base.json", "web/app/tsconfig.json"],
    ]
    assert result.patterns == {"node:web": ("@shared/*", "@web/*", "~web"), "node:api": ()}
    assert [issue.code for issue in result.issues] == ["TSCONFIG_UNREADABLE"]


def test_alias_patterns_with_a_failed_download() -> None:
    """A config that can't be downloaded is missed (the run becomes INCOMPLETE)."""
    fake = FakeConfigs({"tsconfig.json": "{}"}, failing=("tsconfig.json",))
    result = alias_patterns([node_project(".", ["a.js"])], fake.tree, fake.download)
    assert (result.missed, result.patterns) == (["tsconfig.json"], {"node:.": ()})


@pytest.mark.parametrize(
    "code",
    [
        "x = `${ {a: 1}.a } // template text, not a comment`; require('after')",
        "x = `${ f(() => { return {b: 2}; }) }`; require('after')",
        "x = `a \\` // still template`; require('after')",
        "x = (a\n/ b); require('after') // '/ b);…' is a division, not a regex",
        "x = (/ never closed on this line\n); require('after')",
    ],
)
def test_braces_escapes_and_divisions_inside_code(code: str) -> None:
    """Braces inside '${…}' are counted so the template resumes at the right '}'; an escaped
    backtick doesn't end a template; a '/' after a name is a division; a '/' that looks like a
    regex but has no closing '/' on its line is read as a division too."""
    result = scan_js_file("a.js", code, PROJECT, False)
    assert [item.raw_name for item in result.evidence] == ["after"]
