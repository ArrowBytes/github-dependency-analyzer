"""Tests for the requirements.txt parser: every rule of spec 5.5 for requirements files."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, Issue, Project
from analyzer.parsers.python_requirements import (
    Include,
    find_includes,
    logical_lines,
    parse,
    resolve_include,
    split_option,
    strip_comment,
)

PROJECT = Project(id="python:.", path=".", ecosystem="python")
FULL_FIXTURE = Path(__file__).parent / "fixtures" / "python" / "requirements-full.txt"


def parse_text(
    text: str, path: str = "requirements.txt", **options
) -> tuple[list[Evidence], list[Issue]]:
    """Parse text as a requirements file of PROJECT."""
    return parse(path, text, PROJECT, **options)


def only(text: str, **options) -> Evidence:
    """Parse a one-requirement text and return its single Evidence (no issues allowed)."""
    evidence, issues = parse_text(text, **options)
    assert issues == []
    assert len(evidence) == 1
    return evidence[0]


# --- plain requirement lines (PEP 508) --------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "name", "spec"),
    [
        ("flask", "flask", ""),
        ("Flask==3.1.3", "Flask", "==3.1.3"),
        ("requests>=2.31,<3", "requests", "<3,>=2.31"),
        ("django ~= 5.0", "django", "~=5.0"),
        ("python_dotenv", "python_dotenv", ""),
    ],
)
def test_requirement_lines_become_evidence(line: str, name: str, spec: str) -> None:
    """Each valid line gives one 'declared' Evidence with the raw name and version spec."""
    item = only(line)
    assert (item.raw_name, item.version_spec) == (name, spec)
    assert (item.kind, item.scope, item.source_type, item.tags) == (
        "declared",
        "runtime",
        "requirements",
        [],
    )


def test_extras_and_markers_are_kept() -> None:
    """PEP 508 extras and environment markers are recorded separately."""
    item = only('requests[socks,security]>=2.0 ; python_version >= "3.11"')
    assert item.extras == ["security", "socks"]
    assert item.marker == 'python_version >= "3.11"'
    assert item.version_spec == ">=2.0"


def test_line_numbers_and_text_are_kept() -> None:
    """Evidence remembers the 1-based line number, the line text and the project."""
    evidence, _ = parse_text("# header\n\nflask==3.1.3  # web\nrequests\n")
    assert [(e.raw_name, e.line) for e in evidence] == [("flask", 3), ("requests", 4)]
    assert evidence[0].line_text == "flask==3.1.3  # web"
    assert evidence[0].project_id == "python:."
    assert evidence[0].file_path == "requirements.txt"


# --- pip syntax: comments, continuations, options ---------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("flask  # comment", "flask"),
        ("# whole line", ""),
        ("pkg @ git+https://x.org/r.git#egg=pkg", "pkg @ git+https://x.org/r.git#egg=pkg"),
        ("   ", ""),
    ],
)
def test_strip_comment(line: str, expected: str) -> None:
    """Comments are removed, but a '#' inside a URL is kept."""
    assert strip_comment(line) == expected


def test_backslash_continuations_are_joined_at_the_first_line() -> None:
    """'celery \\' + '    >=5.3' is one requirement on line 1."""
    item = only("celery \\\n    >=5.3\n")
    assert (item.raw_name, item.version_spec, item.line) == ("celery", ">=5.3", 1)


def test_comment_line_ending_in_backslash_does_not_continue() -> None:
    """A comment ending in '\\' does not swallow the next line."""
    assert [line.content for line in logical_lines("# note \\\nflask\n")] == ["", "flask"]


def test_file_ending_in_backslash_is_still_read() -> None:
    """A dangling '\\' on the last line doesn't lose the requirement."""
    assert only("flask \\").raw_name == "flask"


def test_hashes_after_a_requirement_are_ignored() -> None:
    """pip-compile style '--hash=...' options on continuation lines are dropped."""
    item = only("pytest==8.3.4 \\\n    --hash=sha256:aaaa \\\n    --hash=sha256:bbbb\n")
    assert (item.raw_name, item.version_spec) == ("pytest", "==8.3.4")


@pytest.mark.parametrize(
    "line",
    [
        "--index-url https://pypi.org/simple",
        "-i https://pypi.org/simple",
        "--extra-index-url https://x.org",
        "-f ./wheels",
        "--find-links=./wheels",
        "--trusted-host x.org",
        "--pre",
        "--require-hashes",
        "--no-binary :all:",
    ],
)
def test_pip_options_name_no_dependency(line: str) -> None:
    """Option lines are skipped silently: no evidence, no issue."""
    assert parse_text(line) == ([], [])


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("-r dev.txt", ("-r", "dev.txt")),
        ("-rdev.txt", ("-r", "dev.txt")),
        ("--requirement=dev.txt", ("--requirement", "dev.txt")),
        ("--requirement dev.txt", ("--requirement", "dev.txt")),
        ("-c  constraints.txt", ("-c", "constraints.txt")),
        ("--pre", ("--pre", "")),
        ("-", ("-", "")),
    ],
)
def test_split_option(content: str, expected: tuple[str, str]) -> None:
    """Short, long, glued and '=' option forms all split the same way."""
    assert split_option(content) == expected


# --- scope from the file name -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "scope"),
    [
        ("requirements.txt", "runtime"),
        ("requirements-dev.txt", "dev"),
        ("dev-requirements.txt", "dev"),
        ("requirements-lint.txt", "dev"),
        ("requirements/docs.txt", "dev"),
        ("requirements-test.txt", "test"),
        ("requirements/tests.txt", "test"),
        ("requirements-testing.txt", "test"),
        ("requirements-docker.txt", "runtime"),
        ("requirements/prod.txt", "runtime"),
    ],
)
def test_scope_comes_from_the_file_name(path: str, scope: str) -> None:
    """dev/lint/docs → dev, test → test, anything else → runtime."""
    assert only("flask", path=path).scope == scope


def test_scope_and_constraint_can_be_given() -> None:
    """The pipeline passes the including file's scope and the constraint flag."""
    item = only("urllib3==2.2.3", path="constraints.txt", scope="dev", constraint=True)
    assert (item.scope, item.tags) == ("dev", ["constraint"])


# --- includes (-r / -c) -----------------------------------------------------------------------


def test_includes_are_listed_not_parsed_as_dependencies() -> None:
    """-r and -c lines produce no evidence; find_includes lists them in order."""
    text = "-r base.txt\n--requirement=more.txt\n-c constraints.txt\nflask\n"
    assert [e.raw_name for e in parse_text(text)[0]] == ["flask"]
    assert find_includes(text) == [
        Include("requirement", "base.txt", 1),
        Include("requirement", "more.txt", 2),
        Include("constraint", "constraints.txt", 3),
    ]


@pytest.mark.parametrize(
    ("including", "target", "expected"),
    [
        ("requirements.txt", "base.txt", "base.txt"),
        ("requirements/dev.txt", "base.txt", "requirements/base.txt"),
        ("requirements/dev.txt", "../requirements.txt", "requirements.txt"),
        ("api/requirements.txt", "./shared/../base.in", "api/base.in"),
    ],
)
def test_include_paths_are_relative_to_the_including_file(
    including: str, target: str, expected: str
) -> None:
    """Targets are resolved from the including file's folder."""
    assert resolve_include(including, Include("requirement", target, 1)) == expected


@pytest.mark.parametrize(
    ("target", "code"),
    [
        ("https://example.org/reqs.txt", "INCLUDE_NOT_FETCHED"),
        ("../../outside.txt", "INCLUDE_NOT_FOUND"),
        ("/etc/requirements.txt", "INCLUDE_NOT_FOUND"),
    ],
)
def test_includes_that_cannot_be_followed_are_issues(target: str, code: str) -> None:
    """URLs are never fetched; paths outside the repository are refused."""
    result = resolve_include("requirements.txt", Include("constraint", target, 4))
    assert isinstance(result, Issue)
    assert result.code == code
    assert f"Line 4: '-c {target}'" in result.message


# --- local, git, URL and ${VAR} requirements --------------------------------------------------


@pytest.mark.parametrize(
    ("line", "path"),
    [
        ("-e .", "requirements.txt"),
        (".", "requirements.txt"),
        ("-e ..", "requirements/dev.txt"),
        ("-e .[dev]", "requirements.txt"),
    ],
)
def test_the_project_installing_itself_is_skipped(line: str, path: str) -> None:
    """'-e .' points at the project's own folder: not a dependency (owner decision 7)."""
    assert parse_text(line, path=path) == ([], [])


@pytest.mark.parametrize(
    ("line", "name", "location", "tags"),
    [
        ("-e ./libs/shared", "shared", "./libs/shared", ["local", "editable"]),
        ("-e libs/shared", "shared", "libs/shared", ["local", "editable"]),
        ("./libs/shared[extra]", "shared", "./libs/shared", ["local"]),
        (
            "./wheels/fast_lib-2.0.0-py3-none-any.whl",
            "fast_lib",
            "./wheels/fast_lib-2.0.0-py3-none-any.whl",
            ["local"],
        ),
        ("./vendor/thing#egg=real-name", "real-name", "./vendor/thing", ["local"]),
        (
            "file:///opt/pkgs/python-dateutil-2.9.0.tar.gz",
            "python-dateutil",
            "/opt/pkgs/python-dateutil-2.9.0.tar.gz",
            ["local"],
        ),
        ("mylib @ file:///opt/mylib", "mylib", "/opt/mylib", ["local"]),
    ],
)
def test_local_paths_are_local_dependencies(
    line: str, name: str, location: str, tags: list[str]
) -> None:
    """Local folders and archives: name from #egg= or the path; no version."""
    item = only(line)
    assert (item.raw_name, item.location, item.tags, item.version_spec) == (
        name,
        location,
        tags,
        "",
    )


@pytest.mark.parametrize(
    ("line", "name", "ref", "kind"),
    [
        ("mylib @ git+https://github.com/acme/mylib.git@main", "mylib", "main", "git-branch"),
        ("mylib @ git+https://github.com/acme/mylib.git", "mylib", "", "git-branch"),
        (
            "git+https://github.com/acme/tool.git@v1.2#egg=acme-tool",
            "acme-tool",
            "v1.2",
            "git-branch",
        ),
        ("git+https://github.com/acme/tool.git@abc1234#egg=tool", "tool", "abc1234", "git-branch"),
        (
            f"git+https://github.com/acme/tool.git@{'a' * 40}#egg=tool",
            "tool",
            "a" * 40,
            "git-commit",
        ),
        ("-e git+https://github.com/acme/tool.git@main#egg=tool", "tool", "main", "git-branch"),
        ("git+https://github.com/acme/some-repo.git@main", "some-repo", "main", "git-branch"),
        ("git+ssh://git@github.com/acme/tool.git@main#egg=tool", "tool", "main", "git-branch"),
        ("git+git@github.com:acme/tool.git@main#egg=tool", "tool", "main", "git-branch"),
    ],
)
def test_git_dependencies_record_their_ref(line: str, name: str, ref: str, kind: str) -> None:
    """Only a full 40-character SHA is a commit (owner decision 6); anything else may move."""
    item = only(line)
    assert (item.raw_name, item.ref) == (name, ref)
    assert item.tags[:2] == ["git", kind]


def test_passwords_in_urls_are_never_kept() -> None:
    """A token inside a git URL does not reach the evidence (and so never the output)."""
    item = only("git+https://user:s3cret@github.com/acme/tool.git@main#egg=tool")
    assert item.location == "https://github.com/acme/tool.git"
    assert "s3cret" not in repr(item)


def test_plain_url_is_a_url_dependency() -> None:
    """A download URL: tagged 'url', name from the archive file name."""
    item = only("https://example.org/downloads/otherlib-1.2.tar.gz")
    assert (item.raw_name, item.tags) == ("otherlib", ["url"])


@pytest.mark.parametrize(
    ("line", "name", "tags"),
    [
        ("internal==${INTERNAL_VERSION}", "internal", ["env-var"]),
        ("git+https://${TOKEN}@github.com/acme/x.git#egg=x", "x", ["git", "env-var"]),
    ],
)
def test_environment_variables_make_the_version_unknown(
    line: str, name: str, tags: list[str]
) -> None:
    """${VAR} is only known when pip runs: keep the name, leave the version empty."""
    item = only(line)
    assert (item.raw_name, item.version_spec, item.tags) == (name, "", tags)
    assert "${TOKEN}" not in item.location


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("${UNKNOWN_PACKAGE}", "UNRESOLVED_VARIABLE"),
        ("https://example.org/download", "UNNAMED_REQUIREMENT"),
        ("-e ./", "UNNAMED_REQUIREMENT"),
    ],
)
def test_unidentifiable_requirements_are_issues(line: str, code: str) -> None:
    """When no package name can be found, an info issue explains why."""
    evidence, issues = parse_text(line, path="sub/requirements.txt")
    assert evidence == []
    assert [(issue.code, issue.severity) for issue in issues] == [(code, "info")]


# --- bad input --------------------------------------------------------------------------------


def test_malformed_line_becomes_issue_not_crash() -> None:
    """An invalid line gives a warning issue and the rest of the file is still read."""
    evidence, issues = parse_text("flask\nthis is not valid!!\nrequests")
    assert [e.raw_name for e in evidence] == ["flask", "requests"]
    assert [(issue.code, issue.severity) for issue in issues] == [("MALFORMED_LINE", "warning")]
    assert "Line 2" in issues[0].message


@pytest.mark.parametrize(
    "text", ["", "\n\n", "\x00\x01garbage", "=== >< !!", "[[[", "a==1==2", "-e", "\\", "@ @"]
)
def test_garbage_never_raises(text: str) -> None:
    """Any text, however broken, returns lists instead of raising."""
    evidence, issues = parse_text(text)
    assert isinstance(evidence, list)
    assert isinstance(issues, list)


def test_full_fixture_file() -> None:
    """The sample file with every rule gives the expected names, in file order."""
    evidence, issues = parse_text(FULL_FIXTURE.read_text())
    assert [e.raw_name for e in evidence] == [
        "shared", "fastlib", "Flask", "requests", "celery", "pytest", "mylib", "acme-tool",
        "otherlib", "internal",
    ]  # fmt: skip
    assert [issue.code for issue in issues] == ["UNRESOLVED_VARIABLE", "MALFORMED_LINE"]
    assert [include.target for include in find_includes(FULL_FIXTURE.read_text())] == [
        "base.txt",
        "constraints.txt",
    ]
