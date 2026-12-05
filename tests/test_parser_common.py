"""Tests for the helpers shared by all parsers (analyzer/parsers/common.py)."""

import pytest
import yaml

from analyzer.parsers.common import (
    YamlLines,
    describe_url,
    find_entry_line,
    find_line,
    git_info,
    load_yaml,
    name_from_path,
    poetry_spec,
    redact,
    scope_from_name,
    spec_from_text,
    strip_password,
    yaml_key,
)


@pytest.mark.parametrize(
    ("name", "default", "scope"),
    [
        ("dev", "optional", "dev"),
        ("lint", "optional", "dev"),
        ("docs", "optional", "dev"),
        ("test", "optional", "test"),
        ("tests", "optional", "test"),
        ("testing", "optional", "test"),
        ("security", "optional", "optional"),
        ("docker", "runtime", "runtime"),
        ("devices", "runtime", "runtime"),
        ("Dev-Tools", "runtime", "dev"),
    ],
)
def test_scope_from_name(name: str, default: str, scope: str) -> None:
    """One rule for file and group names (owner decision 8); whole words only."""
    assert scope_from_name(name, default) == scope


@pytest.mark.parametrize(
    ("text", "spec"),
    [
        ("*", ""),
        ("", ""),
        ("==1.2", "==1.2"),
        (">=1,<2", "<2,>=1"),
        ("1.2.3", "==1.2.3"),
        ("3.*", "==3.*"),
        ("27.0.*", "==27.0.*"),
        ("1.2.x", None),
        ("not a version", None),
    ],
)
def test_spec_from_text(text: str, spec: str | None) -> None:
    """Pipfile version strings become standard Python specifiers (owner decision 3)."""
    assert spec_from_text(text) == spec


@pytest.mark.parametrize(
    ("url", "tags", "location", "ref", "name"),
    [
        (
            "git+https://github.com/a/b.git@main#egg=b",
            ["git", "git-branch"],
            "https://github.com/a/b.git",
            "main",
            "b",
        ),
        (
            "git+https://github.com/a/b.git",
            ["git", "git-branch"],
            "https://github.com/a/b.git",
            "",
            "b",
        ),
        ("file:./libs/x", ["local"], "./libs/x", "", "x"),
        ("https://e.org/p/pkg-1.0.tar.gz", ["url"], "https://e.org/p/pkg-1.0.tar.gz", "", "pkg"),
        ("https://e.org/p/latest", ["url"], "https://e.org/p/latest", "", None),
        ("https://e.org/p/x.zip#egg=real", ["url"], "https://e.org/p/x.zip", "", "real"),
    ],
)
def test_describe_url(url: str, tags: list[str], location: str, ref: str, name: str | None) -> None:
    """URLs are classified as git / local / url, with a name guess where one is reliable."""
    info = describe_url(url)
    assert (info.tags, info.location, info.ref, info.name_guess) == (tags, location, ref, name)


def test_git_info_takes_a_separate_ref() -> None:
    """Pipfile-style {git = url, ref = ...}: the ref decides branch vs commit."""
    assert git_info("https://github.com/a/b.git", "f" * 40).tags == ["git", "git-commit"]
    assert git_info("https://github.com/a/b.git", "").tags == ["git", "git-branch"]
    assert git_info("git+https://github.com/a/b.git@v1", "").ref == "v1"


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("libs/my-lib", "my-lib"),
        ("libs/my-lib/", "my-lib"),
        ("dist/python-dateutil-2.9.0.tar.gz", "python-dateutil"),
        ("dist/odd.whl", None),
        (".", None),
        ("..", None),
    ],
)
def test_name_from_path(path: str, name: str | None) -> None:
    """Folder name, or the name part of an archive file name."""
    assert name_from_path(path) == name


@pytest.mark.parametrize(
    ("url", "clean"),
    [
        ("https://user:tok@github.com/a/b", "https://github.com/a/b"),
        ("https://github.com/a/b", "https://github.com/a/b"),
        ("./local/path", "./local/path"),
    ],
)
def test_strip_password(url: str, clean: str) -> None:
    """'user:token@' is removed; other text is untouched."""
    assert strip_password(url) == clean


def test_redact_removes_credentials_from_a_whole_line() -> None:
    """Every URL in a line loses its 'user:token@' part."""
    line = "x @ git+https://u:secret@h.org/r.git ; extra https://t@h2.org/y"
    assert redact(line) == "x @ git+https://h.org/r.git ; extra https://h2.org/y"


def test_find_line_searches_inside_a_section() -> None:
    """Keys are found after the section header, quoted or not, any letter case."""
    text = '[a]\nflask = "*"\n[b]\n"Flask": "==1"\n'
    assert find_line(text, "flask") == 2
    assert find_line(text, "flask", "[b]") == 4
    assert find_line(text, "missing", "[b]") == 3  # falls back to the section line
    assert find_line(text, "missing") == 1


@pytest.mark.parametrize(
    ("text", "spec"),
    [
        ("*", ""),
        ("^1.2.3", "<2.0.0,>=1.2.3"),
        ("^1.2", "<2.0,>=1.2"),
        ("^0.2.3", "<0.3.0,>=0.2.3"),
        ("^0.0.3", "<0.0.4,>=0.0.3"),
        ("^0", "<1,>=0"),
        ("~1.2.3", "<1.3.0,>=1.2.3"),
        ("~1", "<2,>=1"),
        ("1.2.3", "==1.2.3"),
        ("=1.0", "==1.0"),
        ("1.2.*", "==1.2.*"),
        (">=1, <2", "<2,>=1"),
        (">= 2.0", ">=2.0"),
        ("~=1.4", "~=1.4"),
        ("!=1.5", "!=1.5"),
        ("1.0 || 2.0", None),
        ("^1.2a1", None),
        ("~1.x", None),
        (">=", None),
        (">=1,", None),
    ],
)
def test_poetry_spec(text: str, spec: str | None) -> None:
    """Poetry constraints become PEP 440 ranges (owner decision 3); '||' can't be expressed."""
    assert poetry_spec(text) == spec


def test_find_entry_line_starts_at_the_key() -> None:
    """The same entry under two keys of one section is found under the right key."""
    text = '[deps]\ndev = ["pytest"]\ntest = [\n    "pytest",\n]\n'
    assert find_entry_line(text, "pytest", "[deps]", "dev") == 2
    assert find_entry_line(text, "pytest", "[deps]", "test") == 4
    assert find_entry_line(text, "missing", "[deps]", "test") == 3


# --- YAML helpers (M5b) -----------------------------------------------------------------------

YAML_TEXT = """\
# a comment
importers:

  .:
    dependencies:
      react:
        specifier: ^18.2.0
  'packages/web':
    dependencies:
      react: {specifier: ^18.0.0}
      - not a key
packages:
  "a@npm:1, a@npm:2":
    version: 1.0.0
  bad "quote: x
  plain continuation text
"""


def test_yaml_lines_follow_indentation() -> None:
    """The same key under two parents gets two lines; quoted keys are unquoted."""
    lines = YamlLines(YAML_TEXT)
    assert lines.line_of("importers", ".", "dependencies", "react") == 6
    assert lines.line_of("importers", "packages/web", "dependencies", "react") == 10
    assert lines.line_of("packages", "a@npm:1, a@npm:2") == 13
    assert lines.text_of(13) == '"a@npm:1, a@npm:2":'


def test_yaml_lines_fall_back_to_the_deepest_known_parent() -> None:
    """A missing key → its parent's line; nothing known → line 1; text_of guards the range."""
    lines = YamlLines(YAML_TEXT)
    assert lines.line_of("importers", "docs", "dependencies") == 2
    assert lines.line_of("nothing") == 1
    assert lines.text_of(0) == ""
    assert lines.text_of(999) == ""


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("react: 18.2.0", "react"),
        ("react:", "react"),
        ("'@scope/ui':", "@scope/ui"),
        ('"a@npm:^1, a@npm:^2":', "a@npm:^1, a@npm:^2"),
        ("/react@18.2.0(x@1):", "/react@18.2.0(x@1)"),
        ("no colon here", None),
        ('"unterminated', None),
        ('"quoted" without colon', None),
    ],
)
def test_yaml_key(line: str, key: str | None) -> None:
    """The key part of a YAML line."""
    assert yaml_key(line) == key


def test_load_yaml_is_cached_and_safe() -> None:
    """The same text is parsed once; tags that would build Python objects are refused."""
    text = "a: 1\n"
    assert load_yaml(text) is load_yaml(text)
    with pytest.raises(yaml.YAMLError):
        load_yaml("x: !!python/object/apply:os.system ['echo hi']\n")
