"""Tests for the package.json parser: sections, spec types, scripts, project info, bad input."""

from pathlib import Path

from analyzer.models import Evidence, Project
from analyzer.parsers import node_package_json
from analyzer.parsers.node_package_json import (
    bin_names,
    command_name,
    override_names,
    parse,
    project_info,
)

FIXTURES = Path(__file__).parent / "fixtures" / "node"
PROJECT = Project(id="node:.", path=".", ecosystem="node")
SHA = "0123456789abcdef0123456789abcdef01234567"


def parse_fixture(name: str) -> tuple[list[Evidence], list]:
    """Parse one sample file as the root project's package.json."""
    return parse(name, (FIXTURES / name).read_text(), PROJECT)


def declared(evidence: list[Evidence]) -> list[Evidence]:
    """Only the declarations."""
    return [item for item in evidence if item.kind == "declared"]


def test_sections_give_scopes_and_versions() -> None:
    """Each section's scope; ranges kept, exact versions kept, unbounded ones stored as ''."""
    evidence, issues = parse_fixture("package.json")
    assert issues == []
    summary = [(e.raw_name, e.version_spec, e.scope) for e in declared(evidence)]
    assert summary == [
        ("express", "^4.19.2", "runtime"),
        ("lodash", "4.17.21", "runtime"),
        ("left-pad", "", "runtime"),
        ("chalk", "", "runtime"),
        ("react", "^18.2.0", "runtime"),
        ("shared", "", "runtime"),
        ("local-lib", "", "runtime"),
        ("forked", "", "runtime"),
        ("edge", "", "runtime"),
        ("tarball", "", "runtime"),
        ("catalogued", "", "runtime"),
        ("debug", "4.x", "runtime"),
        ("typescript", "~5.6.0", "dev"),
        ("jest", "^29.7.0", "dev"),
        ("@types/jest", "^29.5.0", "dev"),
        ("@biomejs/biome", "1.9.4", "dev"),
        ("eslint", "^9.0.0", "dev"),
        ("vite", ">=5 <6", "dev"),
        ("lodash", "^4.17.0", "dev"),
        ("react", "^18.0.0", "peer"),
        ("react-dom", "^18.0.0", "optional"),
        ("fsevents", "^2.3.3", "optional"),
    ]
    assert all(e.source_type == "package-json" for e in evidence)


def test_lines_point_at_the_entry_in_its_own_section() -> None:
    """lodash is in two sections: each clue links to its own line."""
    evidence, _ = parse_fixture("package.json")
    lodash = [(e.scope, e.line, e.line_text) for e in declared(evidence) if e.raw_name == "lodash"]
    assert lodash == [
        ("runtime", 19, '"lodash": "4.17.21",'),
        ("dev", 38, '"lodash": "^4.17.0"'),
    ]


def test_tags_locations_and_refs() -> None:
    """Spec types become tags; git passwords are removed from location and line text."""
    evidence, _ = parse_fixture("package.json")
    by_name = {e.raw_name: e for e in declared(evidence) if e.scope == "runtime"}
    assert by_name["chalk"].tags == ["dist-tag"]
    assert (by_name["shared"].tags, by_name["shared"].location) == (["workspace"], "*")
    assert (by_name["local-lib"].tags, by_name["local-lib"].location) == (["local"], "../local-lib")
    forked = by_name["forked"]
    assert (forked.tags, forked.location, forked.ref) == (
        ["git", "git-commit"],
        "github:someone/forked",
        SHA,
    )
    edge = by_name["edge"]
    assert (edge.tags, edge.location, edge.ref) == (
        ["git", "git-branch"],
        "https://github.com/org/edge.git",
        "main",
    )
    assert "secret" not in edge.line_text
    assert by_name["tarball"].tags == ["url"]
    assert by_name["catalogued"].tags == ["catalog"]


def test_alias_is_filed_under_the_real_name() -> None:
    """ "my-react": "npm:react@^18.2.0" → react, with the installed name kept as alias."""
    evidence, _ = parse_fixture("package.json")
    alias = next(e for e in evidence if e.alias)
    assert (alias.raw_name, alias.alias, alias.version_spec, alias.tags) == (
        "react",
        "my-react",
        "^18.2.0",
        ["alias"],
    )


def test_optional_peer_and_bundled() -> None:
    """Optional peer → scope optional + tag peer; 'bundled' only on lodash's runtime copy."""
    evidence, _ = parse_fixture("package.json")
    react_dom = next(e for e in evidence if e.raw_name == "react-dom")
    assert (react_dom.scope, react_dom.tags) == ("optional", ["peer"])
    bundled = [(e.raw_name, e.scope) for e in evidence if "bundled" in e.tags]
    assert bundled == [("lodash", "runtime")]


def test_bundle_true_means_every_runtime_dependency() -> None:
    """ "bundleDependencies": true tags all of "dependencies" and nothing else."""
    text = '{"dependencies": {"a": "1.0.0", "b": "^2"}, "devDependencies": {"c": "1"},\n'
    text += '"bundledDependencies": true}'
    evidence, _ = parse("package.json", text, PROJECT)
    assert [(e.raw_name, "bundled" in e.tags) for e in evidence] == [
        ("a", True),
        ("b", True),
        ("c", False),
    ]


def test_script_references() -> None:
    """A declared package's command in a script → 'referenced' clue on the script's line."""
    evidence, _ = parse_fixture("package.json")
    referenced = [(e.raw_name, e.location, e.line) for e in evidence if e.kind == "referenced"]
    assert referenced == [
        ("typescript", "build", 10),  # tsc, from data/npm_bins.yaml
        ("vite", "build", 10),
        ("jest", "test", 11),  # after 'cross-env CI=1'
        ("eslint", "lint", 12),  # prettier is not declared, so no clue
        ("@biomejs/biome", "format", 15),  # node_modules/.bin/biome
    ]
    first = next(e for e in evidence if e.kind == "referenced")
    assert (first.scope, first.tags, first.version_spec) == ("", ["script"], "")
    assert first.line_text == '"build": "tsc -p . && vite build",'


def test_script_words_are_whole_commands() -> None:
    """'jester-cli' is not jest and '@types/jest' is not the jest command."""
    assert command_name("node_modules/.bin/tsc") == "tsc"
    assert command_name("@types/jest") == "@types/jest"
    assert bin_names("jest") == {"jest"}
    assert bin_names("@types/jest") == set()  # scoped: only via data/npm_bins.yaml
    assert bin_names("TypeScript") == {"typescript", "tsc", "tsserver"}


def test_bins_file_is_readable() -> None:
    """data/npm_bins.yaml loads and every value is a list of command names."""
    bins = node_package_json.known_bins()
    assert bins["@biomejs/biome"] == ["biome"]
    assert all(isinstance(commands, list) for commands in bins.values())


def test_project_info() -> None:
    """name, engines.<tool> and packageManager are project facts, not dependencies."""
    text = (FIXTURES / "package.json").read_text()
    assert project_info(text) == {
        "name": "full-app",
        "engines.node": ">=18",
        "engines.npm": ">=9",
        "packageManager": "npm@10.8.2",
    }
    assert project_info('{"engines": {"node": 18}, "name": 5}') == {}
    assert project_info("not json") == {}


def test_invalid_json_is_one_issue() -> None:
    """A syntax error → MALFORMED_FILE, no evidence, no crash."""
    evidence, issues = parse_fixture("broken/package-invalid.json")
    assert evidence == []
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]
    assert "trailing comma" in issues[0].message


def test_top_level_must_be_an_object() -> None:
    """A JSON list is not a package.json."""
    evidence, issues = parse("package.json", "[1, 2]", PROJECT)
    assert evidence == []
    assert [issue.code for issue in issues] == ["MALFORMED_FILE"]


def test_bad_entries_are_issues_and_the_rest_is_kept() -> None:
    """Non-text and unreadable specs, a section that isn't an object; scripts that aren't text."""
    evidence, issues = parse_fixture("broken/package-bad-entries.json")
    assert [(e.raw_name, e.version_spec) for e in evidence] == [("ok", "^1.0.0")]
    assert [(issue.code, issue.message) for issue in issues] == [
        ("MALFORMED_ENTRY", "Entry 'number' could not be read: its version is not text."),
        (
            "MALFORMED_ENTRY",
            "Entry 'nonsense' could not be read: '^^1 !!' is not an npm version, range, tag "
            "or location.",
        ),
        (
            "MALFORMED_ENTRY",
            "Entry 'devDependencies' could not be read: it should map names to versions.",
        ),
    ]


def test_one_line_file_points_at_line_1() -> None:
    """Minified package.json: every clue links to line 1."""
    evidence, _ = parse(
        "package.json", '{"dependencies": {"a": "^1"}, "scripts": {"t": "a"}}', PROJECT
    )
    assert [(e.kind, e.line) for e in evidence] == [("declared", 1), ("referenced", 1)]


def test_override_names() -> None:
    """yarn resolutions, npm overrides (nested too) and pnpm.overrides → the forced packages."""
    text = """{
      "resolutions": {"**/@types/node": "18.x", "parent/child": "1", "lru-cache@^10": "x",
                      "**/sockjs/uuid": "3"},
      "overrides": {"foo": {"bar@2": "1.0", ".": "2"}, "@s/p": "1"},
      "pnpm": {"overrides": {"a>b@^1": "2", "Zed": "1"}}
    }"""
    assert override_names(text) == [
        "@s/p", "@types/node", "b", "bar", "child", "foo", "lru-cache", "uuid", "zed",
    ]  # fmt: skip
    assert override_names('{"name": "x"}') == []
    assert override_names("not json") == []
