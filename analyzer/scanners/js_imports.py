"""Find the imports in JavaScript and TypeScript files (spec 5.8). Nothing is run.

Comments are removed first (replaced by spaces, so every position and line number stays the
same), then regular expressions find:

- import x from 'pkg', import { a, b } from "pkg" (also across several lines), import * as n …
- import 'pkg'                         (imported only for its side effects)
- export { a } from 'pkg', export * from 'pkg'
- require('pkg')                       (CommonJS)
- import('pkg')                        → tag "dynamic"
- import type … / export type … from   → tag "type-only" (TypeScript; Flow's 'import typeof')

A require() / import() whose argument is not a written string is only counted.

The text after the quotes (the "specifier") becomes a package name: 'lodash/fp' → lodash,
'@scope/pkg/sub' → @scope/pkg. Not packages, so skipped: './x', '../x', '/x', URLs and other
'scheme:' specifiers, 'node:fs', '@/x', '~/x', '#x' (bundler and package.json aliases for the
project's own files) and the aliases the project's tsconfig.json / jsconfig.json define.
Node's own modules ('fs', 'path', …, data/node_builtins.yaml) are kept with the tag "builtin",
because some of those names are also npm packages.

Removing comments needs care: '//' inside a string ("http://…") or a regular expression
(/a\\/\\/b/) is not a comment, and template literals (`…${…}…`) can hold code. The function
walks the text and keeps track of which of these it is in.
"""

import functools
import re
from pathlib import Path

import yaml

from analyzer.models import Project
from analyzer.scanners.common import ScanResult, dynamic_issue, observed_evidence

SOURCE_TYPE = "js-import"
BUILTINS_FILE = Path(__file__).resolve().parents[2] / "data" / "node_builtins.yaml"
SPECIAL = re.compile(r"[/'\"`{}]")
REGEX_CAN_FOLLOW = frozenset("(,=:[!&|?{};+-*%<>~^")  # after these, '/' starts a regex
NOT_MEMBER = r"(?<![\w$.])"  # 'import' / 'require' as words, not 'obj.require'
STATIC = re.compile(
    NOT_MEMBER + r"(?:import|export)\s+(?:(type|typeof)\s+)?[\w$*{}\s,]*?\bfrom\s*(['\"])"
    r"([^'\"\n]+)\2"
)
SIDE_EFFECT = re.compile(NOT_MEMBER + r"import\s*(['\"])([^'\"\n]+)\1")
LITERAL_CALL = re.compile(NOT_MEMBER + r"(require|import)\s*\(\s*(['\"`])([^'\"`\n$]+)\2\s*[,)]")
ANY_CALL = re.compile(NOT_MEMBER + r"(?:require|import)\s*\(")
LOCAL_PREFIXES = (".", "/", "~", "#", "@/")
NPM_NAME = re.compile(r"(?:@[a-z0-9~-][\w.~-]*/)?[a-z0-9~-][\w.~-]*", re.IGNORECASE)


# --- removing comments --------------------------------------------------------------------------


def strip_comments(text: str) -> str:
    """The text with every // and /* */ comment replaced by spaces (line breaks kept)."""
    out = list(text)
    position, size = 0, len(text)
    previous = ""  # the last character of code before this point (decides regex vs division)
    open_expressions: list[int] = []  # for each '${' inside a template: braces opened since
    in_template = False
    while position < size:
        if in_template:
            position, in_template, previous = skip_template(text, position, open_expressions)
            continue
        match = SPECIAL.search(text, position)
        if match is None:
            break
        before = text[position : match.start()].rstrip()
        previous = before[-1] if before else previous
        position = match.start()
        char, following = text[position], text[position + 1 : position + 2]
        if char == "/" and following in ("/", "*"):
            end = comment_end(text, position)
            for index in range(position, end):
                if out[index] != "\n":
                    out[index] = " "
            position = end
            continue
        if char in "'\"":
            position = skip_string(text, position)
        elif char == "`":
            in_template, position = True, position + 1
        elif char == "/":
            regex = previous == "" or previous in REGEX_CAN_FOLLOW
            position = skip_regex(text, position) if regex else position + 1
        elif char == "{":
            if open_expressions:
                open_expressions[-1] += 1
            position += 1
        else:  # "}": closes a block, or a template's '${ … }'
            if open_expressions and open_expressions[-1] == 0:
                open_expressions.pop()
                in_template = True
            elif open_expressions:
                open_expressions[-1] -= 1
            position += 1
        previous = char
    return "".join(out)


def comment_end(text: str, start: int) -> int:
    """Where the comment starting at start ends: the line break, or after '*/'."""
    if text[start + 1] == "/":
        end = text.find("\n", start)
        return len(text) if end < 0 else end
    end = text.find("*/", start + 2)
    return len(text) if end < 0 else end + 2


def skip_string(text: str, start: int) -> int:
    """The position after a '…' or "…" string (or at the line break if it never closes)."""
    quote, position = text[start], start + 1
    while position < len(text):
        char = text[position]
        if char == "\\":
            position += 2
        elif char == quote:
            return position + 1
        elif char == "\n":
            return position
        else:
            position += 1
    return len(text)


def skip_template(text: str, start: int, open_expressions: list[int]) -> tuple[int, bool, str]:
    """Inside a `template`: go to its end, or into a '${' expression.

    Returns (position, still inside the template text?, last character read).
    """
    position = start
    while position < len(text):
        char = text[position]
        if char == "\\":
            position += 2
        elif char == "`":
            return position + 1, False, "`"
        elif char == "$" and text[position + 1 : position + 2] == "{":
            open_expressions.append(0)
            return position + 2, False, "{"
        else:
            position += 1
    return len(text), False, "`"


def skip_regex(text: str, start: int) -> int:
    """The position after a /regex/; if the line ends first it was a division: start + 1."""
    position, in_class = start + 1, False
    while position < len(text):
        char = text[position]
        if char == "\\":
            position += 2
            continue
        if char == "\n":
            return start + 1
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            return position + 1
        position += 1
    return start + 1


# --- specifiers ---------------------------------------------------------------------------------


@functools.cache
def node_builtins() -> frozenset[str]:
    """data/node_builtins.yaml, read once."""
    data = yaml.safe_load(BUILTINS_FILE.read_text(encoding="utf-8")) or {}
    return frozenset(str(name) for name in data.get("builtins", []))


def package_of(specifier: str) -> str | None:
    """'lodash/fp' → 'lodash', '@scope/pkg/sub' → '@scope/pkg'; None when it is not a package
    (relative or absolute path, URL or other 'scheme:', '@/', '~/', '#' aliases, loaders) or
    not a valid npm name (',' or '${dep}', read from code that a program writes out as text)."""
    specifier = specifier.strip().split("?", 1)[0]
    if not specifier or specifier.startswith(LOCAL_PREFIXES) or ":" in specifier:
        return None
    if "!" in specifier:  # webpack loader syntax 'style-loader!./x.css'
        return None
    parts = specifier.split("/")
    name = "/".join(parts[:2]) if specifier.startswith("@") else parts[0]
    return name if NPM_NAME.fullmatch(name) else None


def is_alias(specifier: str, patterns: tuple[str, ...]) -> bool:
    """True if a tsconfig 'paths' pattern ('@app/*', 'utils') covers the specifier."""
    for pattern in patterns:
        if "*" in pattern:
            prefix, _, suffix = pattern.partition("*")
            if specifier.startswith(prefix) and specifier.endswith(suffix):
                return True
        elif specifier == pattern:
            return True
    return False


# --- files --------------------------------------------------------------------------------------


def find_imports(code: str) -> tuple[list[tuple[int, str, list[str]]], list[int]]:
    """(position of the specifier, specifier, tags) of every import in comment-free code, and
    the positions of require()/import() calls with a computed argument."""
    found: dict[int, tuple[int, str, list[str]]] = {}
    for match in STATIC.finditer(code):
        found[match.start(3)] = (
            match.start(3),
            match.group(3),
            ["type-only"] if match.group(1) else [],
        )
    for match in SIDE_EFFECT.finditer(code):
        found[match.start(2)] = (match.start(2), match.group(2), [])
    literal_calls: set[int] = set()
    for match in LITERAL_CALL.finditer(code):
        literal_calls.add(match.start())
        tags = ["dynamic"] if match.group(1) == "import" else []
        found[match.start(3)] = (match.start(3), match.group(3), tags)
    computed = [m.start() for m in ANY_CALL.finditer(code) if m.start() not in literal_calls]
    return [found[position] for position in sorted(found)], computed


def scan_js_file(
    path: str, text: str, project: Project, is_test: bool, aliases: tuple[str, ...] = ()
) -> ScanResult:
    """The imports of one JavaScript/TypeScript file, as observed Evidence for its project.

    aliases: the project's tsconfig/jsconfig 'paths' patterns (imports of its own files).
    """
    code = strip_comments(text)
    lines = text.splitlines()
    hits, computed = find_imports(code)
    result = ScanResult(unknown_dynamic=len(computed))
    for position, specifier, tags in hits:
        if specifier.startswith("node:") or is_alias(specifier, aliases):
            continue
        name = package_of(specifier)
        if name is None:
            continue
        builtin = ["builtin"] if name in node_builtins() else []
        line = code.count("\n", 0, position) + 1
        result.evidence.append(
            observed_evidence(name, specifier, line, lines[line - 1], [*tags, *builtin],
                              path, project, is_test, SOURCE_TYPE)
        )  # fmt: skip
    if computed:
        places = [f"line {code.count(chr(10), 0, position) + 1}" for position in computed]
        result.issues.append(dynamic_issue(path, places))
    return result
