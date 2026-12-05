"""Find the imports in Python files and Jupyter notebooks (spec 5.8). Nothing is run.

The code is read with Python's `ast` module: it turns the text into a tree of statements
("abstract syntax tree") without executing anything. Each import becomes 'observed' Evidence:

- 'import a.b' and 'from a.b import c' → package 'a' (the full module 'a.b' is kept in
  location, for M8's mapping of names such as 'google.cloud');
- relative imports ('from . import x', 'from .models import y') are the project's own code: skipped;
- inside 'try: … except ImportError:' → tag "optional" (the code works without it);
- inside 'if TYPE_CHECKING:' → tag "type-only" (only read by type checkers);
- importlib.import_module("x") / __import__("x") with a written name → tag "dynamic"; with a
  computed name the module can't be known, so the line is only counted.

A file Python can't read (often Python 2 code) is searched line by line with a regular
expression instead (tag "regex-fallback") and reported as MALFORMED_SOURCE.

Notebooks (.ipynb) are JSON; their code cells are read as Python. Lines starting with '%'
(IPython magics) or '!' (shell commands) are blanked first, so line numbers stay right.
Evidence from a notebook carries the cell number (1-based, counting every cell) and the line
inside that cell.
"""

import ast
import json
import re
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.common import malformed_file_issue, redact

SOURCE_TYPE = "python-import"
NOTEBOOK_SOURCE_TYPE = "notebook-import"
IMPORT_ERRORS = frozenset({"ImportError", "ModuleNotFoundError"})
FALLBACK_IMPORT = re.compile(
    r"^\s*import\s+([\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*)"
)
FALLBACK_FROM = re.compile(r"^\s*from\s+([\w.]+)\s+import\b")
PYTHON_CELL_MAGICS = frozenset({"time", "timeit", "capture", "prun"})  # the cell is still Python


@dataclass
class ImportHit:
    """One import found in the code: the full module name, its line and its tags."""

    module: str
    line: int
    tags: list[str] = field(default_factory=list)


@dataclass
class ScanResult:
    """What scanning one file gave: clues, problems, and dynamic imports with computed names."""

    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    unknown_dynamic: int = 0


# --- finding imports in Python code -----------------------------------------------------------


class ImportFinder(ast.NodeVisitor):
    """Walks the syntax tree and collects every import, with the tags of where it sits."""

    def __init__(self) -> None:
        """Start with no imports and no surrounding try / if TYPE_CHECKING."""
        self.hits: list[ImportHit] = []
        self.unknown_dynamic: list[int] = []
        self.context: list[str] = []

    @contextmanager
    def inside(self, tag: str | None) -> Iterator[None]:
        """Tag every import found in the 'with' block (no tag: nothing changes)."""
        if tag is not None:
            self.context.append(tag)
        try:
            yield
        finally:
            if tag is not None:
                self.context.pop()

    def add(self, module: str, line: int, *tags: str) -> None:
        """Record one import with the current context's tags (each tag once)."""
        all_tags = list(dict.fromkeys([*self.context, *tags]))
        self.hits.append(ImportHit(module, line, all_tags))

    def visit_Import(self, node: ast.Import) -> None:
        """'import a.b, c as d' → a.b and c."""
        for alias in node.names:
            self.add(alias.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """'from a.b import c' → a.b; relative imports (level > 0) are the project's own code."""
        if node.level == 0 and node.module:
            self.add(node.module, node.lineno)

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        """Imports in a try that catches ImportError (body and handlers) are optional."""
        tag = "optional" if catches_import_error(node.handlers) else None
        with self.inside(tag):
            for statement in [*node.body, *node.handlers]:
                self.visit(statement)
        for statement in [*node.orelse, *node.finalbody]:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_If(self, node: ast.If) -> None:
        """The body of 'if TYPE_CHECKING:' is type-only; its 'else' part runs normally."""
        self.visit(node.test)
        with self.inside("type-only" if is_type_checking(node.test) else None):
            for statement in node.body:
                self.visit(statement)
        for statement in node.orelse:
            self.visit(statement)

    def visit_Call(self, node: ast.Call) -> None:
        """importlib.import_module("x") / __import__("x"): a dynamic import."""
        if is_dynamic_import(node.func):
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                if not first.value.startswith("."):  # relative: the project's own code
                    self.add(first.value, node.lineno, "dynamic")
            else:
                self.unknown_dynamic.append(node.lineno)
        self.generic_visit(node)


def catches_import_error(handlers: list[ast.ExceptHandler]) -> bool:
    """True if one 'except' catches ImportError / ModuleNotFoundError, or is a bare 'except:'."""
    for handler in handlers:
        if handler.type is None:
            return True
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(dotted_tail(name) in IMPORT_ERRORS for name in names):
            return True
    return False


def is_type_checking(test: ast.expr) -> bool:
    """'TYPE_CHECKING' or 'typing.TYPE_CHECKING' (any module prefix)."""
    return dotted_tail(test) == "TYPE_CHECKING"


def is_dynamic_import(func: ast.expr) -> bool:
    """'__import__', 'import_module' or 'importlib.import_module'."""
    return dotted_tail(func) in ("__import__", "import_module")


def dotted_tail(node: ast.expr) -> str:
    """The last name of 'a.b.C' or 'C'; '' for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def find_imports(code: str) -> tuple[list[ImportHit], list[int]] | None:
    """Every import in the code and the lines of computed dynamic imports; None if Python
    can't read the code. Warnings about the code (e.g. odd escapes) are silenced."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    finder = ImportFinder()
    finder.visit(tree)
    return finder.hits, finder.unknown_dynamic


def find_imports_by_line(code: str) -> list[ImportHit]:
    """Fallback for code Python can't read: 'import a, b' and 'from a import x' lines."""
    hits: list[ImportHit] = []
    for number, line in enumerate(code.splitlines(), start=1):
        if match := FALLBACK_IMPORT.match(line):
            for part in match.group(1).split(","):
                hits.append(ImportHit(part.split()[0], number, ["regex-fallback"]))
        elif (match := FALLBACK_FROM.match(line)) and not match.group(1).startswith("."):
            hits.append(ImportHit(match.group(1), number, ["regex-fallback"]))
    return hits


def read_code(code: str) -> tuple[list[ImportHit], list[int], bool]:
    """(imports, computed dynamic import lines, whether the line-by-line fallback was used)."""
    found = find_imports(code)
    if found is None:
        return find_imports_by_line(code), [], True
    return found[0], found[1], False


# --- files --------------------------------------------------------------------------------------


def scan_python_file(path: str, text: str, project: Project, is_test: bool) -> ScanResult:
    """The imports of one .py file, as observed Evidence for its project."""
    hits, unknown_dynamic, fallback = read_code(text)
    lines = text.splitlines()
    result = ScanResult(unknown_dynamic=len(unknown_dynamic))
    for hit in hits:
        line_text = lines[hit.line - 1] if hit.line <= len(lines) else ""
        result.evidence.append(
            observed(hit, path, line_text, project, is_test, SOURCE_TYPE, cell=None)
        )
    if fallback:
        result.issues.append(syntax_issue(path, "the file"))
    if unknown_dynamic:
        result.issues.append(dynamic_issue(path, [f"line {line}" for line in unknown_dynamic]))
    return result


def scan_notebook(path: str, text: str, project: Project, is_test: bool) -> ScanResult:
    """The imports of a Jupyter notebook's code cells (cell number + line inside the cell)."""
    result = ScanResult()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        result.issues.append(malformed_file_issue(path, f"not valid JSON ({error.msg})"))
        return result
    if not isinstance(data, dict):
        result.issues.append(malformed_file_issue(path, "expected a JSON object at the top"))
        return result
    language = notebook_language(data)
    if language not in ("", "python"):
        result.issues.append(other_language_issue(path, language))
        return result
    unreadable: list[str] = []
    unknown: list[str] = []
    for number, cell in enumerate(notebook_cells(data), start=1):
        code = python_code(cell)
        if code is None:
            continue
        hits, unknown_dynamic, fallback = read_code(code)
        lines = code.splitlines()
        for hit in hits:
            result.evidence.append(
                observed(hit, path, lines[hit.line - 1], project, is_test,
                         NOTEBOOK_SOURCE_TYPE, cell=number)
            )  # fmt: skip
        unreadable += [f"cell {number}"] if fallback else []
        unknown += [f"cell {number} line {line}" for line in unknown_dynamic]
    result.unknown_dynamic = len(unknown)
    if unreadable:
        result.issues.append(syntax_issue(path, ", ".join(unreadable)))
    if unknown:
        result.issues.append(dynamic_issue(path, unknown))
    return result


def notebook_language(data: dict[str, Any]) -> str:
    """The notebook's language in lowercase ('python', 'r', 'julia'); '' if not recorded."""
    metadata = data.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    for key, field_name in (("kernelspec", "language"), ("language_info", "name")):
        section = metadata.get(key)
        if isinstance(section, dict) and isinstance(section.get(field_name), str):
            return section[field_name].lower()
    return ""


def notebook_cells(data: dict[str, Any]) -> list[Any]:
    """The cells of a notebook: 'cells' (format 4) or 'worksheets[].cells' (format 3)."""
    if isinstance(data.get("cells"), list):
        return data["cells"]
    cells: list[Any] = []
    worksheets = data.get("worksheets")
    for sheet in worksheets if isinstance(worksheets, list) else []:
        if isinstance(sheet, dict) and isinstance(sheet.get("cells"), list):
            cells.extend(sheet["cells"])
    return cells


def python_code(cell: Any) -> str | None:
    """A code cell's text with magic and shell lines blanked; None for other cells and for
    cells run by a non-Python cell magic ('%%bash', '%%html', ...)."""
    if not isinstance(cell, dict) or cell.get("cell_type") != "code":
        return None
    source = cell.get("source", cell.get("input", ""))  # format 4: source, format 3: input
    text = "".join(source) if isinstance(source, list) else str(source)
    lines = text.splitlines()
    first = lines[0].strip() if lines else ""
    if first.startswith("%%"):
        magic = first[2:].split(maxsplit=1)[0] if len(first) > 2 else ""
        if magic not in PYTHON_CELL_MAGICS:
            return None
    return "\n".join("" if line.lstrip().startswith(("%", "!")) else line for line in lines)


# --- evidence and issues ------------------------------------------------------------------------


def observed(
    hit: ImportHit,
    path: str,
    line_text: str,
    project: Project,
    is_test: bool,
    source_type: str,
    cell: int | None,
) -> Evidence:
    """One 'observed' Evidence: the top-level package name, the full module in location."""
    return Evidence(
        kind="observed",
        raw_name=hit.module.split(".", 1)[0],
        version_spec="",
        file_path=path,
        line=hit.line,
        line_text=redact(line_text.strip()),
        project_id=project.id,
        scope="test" if is_test else "",
        source_type=source_type,
        tags=[*hit.tags, *(["test"] if is_test else [])],
        location=hit.module,
        cell=cell,
    )


def syntax_issue(path: str, where: str) -> Issue:
    """MALFORMED_SOURCE: Python could not read the code, so imports were found line by line."""
    return Issue(
        code="MALFORMED_SOURCE",
        severity="warning",
        file=path,
        message=f"{path}: Python could not read {where} (e.g. Python 2 code, a syntax error, or "
        "a notebook magic spread over several lines); its imports were found line by line instead.",
        hint="Imports written across several lines may be missed in this file.",
    )


def dynamic_issue(path: str, places: list[str]) -> Issue:
    """DYNAMIC_IMPORT_UNKNOWN: an import whose module name is computed while the code runs."""
    return Issue(
        code="DYNAMIC_IMPORT_UNKNOWN",
        severity="info",
        file=path,
        message=f"{path}: {len(places)} dynamic import(s) with a computed module name "
        f"({', '.join(places)}); the modules they load can't be known without running the code.",
        hint="Packages loaded this way may show as not observed.",
    )


def other_language_issue(path: str, language: str) -> Issue:
    """NOTEBOOK_NOT_PYTHON: a notebook in another language (R, Julia, ...) is not scanned."""
    return Issue(
        code="NOTEBOOK_NOT_PYTHON",
        severity="info",
        file=path,
        message=f"{path} is a {language} notebook, so its imports are not scanned.",
        hint="Only Python notebooks are scanned.",
    )
