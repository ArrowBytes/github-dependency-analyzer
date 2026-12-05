"""Parsers for setup.py and setup.cfg (spec 5.5).

setup.py is a Python program, but we never run it: Python's `ast` module reads it as a labelled
structure, and we only take values written out literally in the setup(...) call:
  install_requires (runtime), extras_require (by group name), tests_require (test),
  setup_requires (build).
Owner decision 5: a value may also be a simple module-level variable (REQUIRES = [...]) or
lists joined with '+'. Anything computed (e.g. read from a file) becomes an info issue.

setup.cfg is an INI file read with configparser: [options] holds the same keys as setup.py and
[options.extras_require] the extras.
"""

import ast
import configparser
from dataclasses import dataclass
from typing import Any

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.common import (
    find_entry_line,
    malformed_file_issue,
    requirement_evidence,
    scope_from_name,
)

KEYWORD_SCOPES = {"install_requires": "runtime", "tests_require": "test", "setup_requires": "build"}
EXTRAS = "extras_require"
SETUP_PY = "setup-py"
SETUP_CFG = "setup-cfg"
CFG_DIRECTIVES = ("file:", "attr:")


class Unresolvable(Exception):
    """Raised when a value is computed and can't be read without running the code."""


@dataclass
class Located:
    """A string from setup.py, the line it starts on, and whether its source spans several lines."""

    text: str
    line: int
    spans_lines: bool = False


# --- setup.py ---------------------------------------------------------------------------------


def parse_setup_py(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read setup.py with ast (never executed); return Evidence for literal requirements."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as error:
        line = getattr(error, "lineno", None)
        where = f" on line {line}" if line else ""
        return [], [
            malformed_file_issue(
                path, f"Python syntax error{where} (e.g. Python 2 code); it is read, never run"
            )
        ]
    call = find_setup_call(tree)
    if call is None:
        return [], []
    variables = module_variables(tree)
    lines = text.splitlines()
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    for keyword in call.keywords:
        if keyword.arg not in KEYWORD_SCOPES and keyword.arg != EXTRAS:
            continue
        try:
            groups = keyword_requirements(keyword, variables)
        except Unresolvable:
            issues.append(computed_issue(path, keyword.arg or "", keyword.value.lineno))
            continue
        for scope, located in groups:
            line_text = lines[located.line - 1].strip() if located.line <= len(lines) else ""
            found, problem = requirement_evidence(
                located.text, path, located.line, line_text, project, scope, SETUP_PY
            )
            if found is not None:
                evidence.append(found)
            if problem is not None:
                issues.append(problem)
    return evidence, issues


def setup_py_name(text: str) -> str | None:
    """The name=... of the setup(...) call, if written literally (or as a simple variable)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    call = find_setup_call(tree)
    keyword = next((k for k in call.keywords if k.arg == "name"), None) if call else None
    if keyword is None:
        return None
    try:
        name = resolve(keyword.value, module_variables(tree))
    except Unresolvable:
        return None
    return name.text.strip() or None if isinstance(name, Located) else None


def setup_cfg_name(text: str) -> str | None:
    """[metadata] name = ... of setup.cfg."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    name = parser.get("metadata", "name", fallback="").strip()
    return name or None


def find_setup_call(tree: ast.Module) -> ast.Call | None:
    """The first setup(...) / setuptools.setup(...) call anywhere in the file."""
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "setup")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "setup")
        )
    ]
    return min(calls, key=lambda node: (node.lineno, node.col_offset)) if calls else None


def module_variables(tree: ast.Module) -> dict[str, Any]:
    """Top-level `NAME = <literal>` assignments we can read without running anything."""
    variables: dict[str, Any] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            targets, value = [statement.target], statement.value
        else:
            continue
        try:
            resolved = resolve(value, variables)
        except Unresolvable:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                variables[target.id] = resolved
    return variables


def resolve(node: ast.expr, variables: dict[str, Any]) -> Any:
    """Read a literal value: str → Located; lists/tuples, dicts, known names and list + list."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return Located(node.value, node.lineno, (node.end_lineno or node.lineno) > node.lineno)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [resolve(element, variables) for element in node.elts]
    if isinstance(node, ast.Dict):
        result: dict[str, Any] = {}
        for key, value in zip(node.keys, node.values, strict=True):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                raise Unresolvable  # also '**other' (key is None)
            result[key.value] = resolve(value, variables)
        return result
    if isinstance(node, ast.Name) and node.id in variables:
        return variables[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = resolve(node.left, variables), resolve(node.right, variables)
        if isinstance(left, list) and isinstance(right, list):
            return left + right
    raise Unresolvable


def keyword_requirements(
    keyword: ast.keyword, variables: dict[str, Any]
) -> list[tuple[str, Located]]:
    """(scope, requirement) pairs of one setup() keyword such as install_requires."""
    value = resolve(keyword.value, variables)
    if keyword.arg in KEYWORD_SCOPES:
        return [(KEYWORD_SCOPES[keyword.arg], item) for item in flatten(value)]
    if not isinstance(value, dict):
        raise Unresolvable
    return [
        (scope_from_name(group, "optional"), item)
        for group, items in value.items()
        for item in flatten(items)
    ]


def flatten(value: Any) -> list[Located]:
    """A requirement list, or one string with a requirement per line, as Located items."""
    if isinstance(value, Located):
        step = 1 if value.spans_lines else 0  # an escaped '\n' stays on the same source line
        return [
            Located(text.strip(), value.line + offset * step)
            for offset, text in enumerate(value.text.splitlines())
            if text.strip() and not text.strip().startswith("#")
        ]
    if isinstance(value, list):
        return [item for element in value for item in flatten(element)]
    raise Unresolvable


def computed_issue(path: str, keyword: str, line: int) -> Issue:
    """Issue for a setup() value that is computed, so it can't be read without running code."""
    return Issue(
        code="COMPUTED_VALUE",
        severity="info",
        file=path,
        message=f"Line {line}: {keyword} is computed by code, so its dependencies are unable "
        "to be determined (setup.py is read, never run).",
        hint="If it reads a requirements file, that file is analyzed when it is a "
        "requirements*.txt.",
    )


# --- setup.cfg --------------------------------------------------------------------------------


def parse_setup_cfg(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read setup.cfg: [options] install_requires/tests_require/setup_requires and extras."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]  # keep key case
    try:
        parser.read_string(text)
    except configparser.Error as error:
        return [], [malformed_file_issue(path, str(error).splitlines()[0])]
    lists: list[tuple[str, str, str, str]] = []  # (header, key, scope, value)
    if parser.has_section("options"):
        for key, scope in KEYWORD_SCOPES.items():
            if parser.has_option("options", key):
                lists.append(("[options]", key, scope, parser.get("options", key)))
    extras_section = "options.extras_require"
    if parser.has_section(extras_section):
        for group in parser.options(extras_section):
            scope = scope_from_name(group, "optional")
            value = parser.get(extras_section, group)
            lists.append((f"[{extras_section}]", group, scope, value))
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    lines = text.splitlines()
    for header, key, scope, value in lists:
        if value.strip().startswith(CFG_DIRECTIVES):
            issues.append(directive_issue(path, key, value.strip()))
            continue
        for requirement in cfg_entries(value):
            line = find_entry_line(text, requirement, header, key)
            found, problem = requirement_evidence(
                requirement, path, line, lines[line - 1].strip(), project, scope, SETUP_CFG
            )
            if found is not None:
                evidence.append(found)
            if problem is not None:
                issues.append(problem)
    return evidence, issues


def cfg_entries(value: str) -> list[str]:
    """The requirements of a multi-line setup.cfg value (comments and blank lines dropped)."""
    entries = []
    for raw in value.splitlines():
        text = raw.split(" #", 1)[0].strip()
        if text and not text.startswith(("#", ";")):
            entries.append(text)
    return entries


def directive_issue(path: str, key: str, value: str) -> Issue:
    """Issue for 'file:' / 'attr:' values, which setuptools resolves at build time."""
    return Issue(
        code="DYNAMIC_DEPENDENCIES",
        severity="info",
        file=path,
        message=f"{path}: {key} = '{value}' is filled in at build time.",
        hint="If it names a requirements*.txt file, that file is analyzed too.",
    )
