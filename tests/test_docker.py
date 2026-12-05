"""Tests for the Dockerfile and Compose parsers (analyzer/parsers/docker.py, spec 5.7)."""

from pathlib import Path

import pytest

from analyzer.models import Evidence, FileLink, Project
from analyzer.parsers import docker
from analyzer.parsers.docker import (
    ImageRef,
    find_installer,
    instructions,
    is_path_or_url,
    is_service,
    parse_compose,
    parse_dockerfile,
    run_command,
    split_image,
    substitute,
)

FIXTURES = Path(__file__).parent / "fixtures" / "docker"
PROJECT = Project(id="python:.", path=".", ecosystem="python", has_manifest=True)
DIGEST = "sha256:" + "0123456789abcdef" * 4


def rows(evidence: list[Evidence]) -> list[tuple]:
    """(line, ecosystem, name, version spec, scope, tags) of each evidence item."""
    return [
        (item.line, item.ecosystem, item.raw_name, item.version_spec, item.scope, item.tags)
        for item in evidence
    ]


def dockerfile(text: str, path: str = "Dockerfile") -> docker.DockerFileResult:
    """Parse a Dockerfile written in the test."""
    return parse_dockerfile(path, text, PROJECT)


def compose(text: str, path: str = "docker-compose.yml") -> docker.DockerFileResult:
    """Parse a Compose file written in the test."""
    return parse_compose(path, text, PROJECT)


def codes(result: docker.DockerFileResult) -> list[str]:
    """Issue codes in order."""
    return [issue.code for issue in result.issues]


# --- the Dockerfile fixture -------------------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_dockerfile() -> docker.DockerFileResult:
    """tests/fixtures/docker/Dockerfile: three stages, every kind of RUN install."""
    return dockerfile((FIXTURES / "Dockerfile").read_text())


def test_dockerfile_fixture_gives_images_and_packages(fixture_dockerfile) -> None:
    """Base images (ARG defaults filled in), npm/yarn/pip installs, COPY --from an image.

    'FROM base AS final' stands on the python image, so that image is runtime; the node
    stage only builds files (scope build). 'COPY --from=frontend' names a stage: skipped.
    """
    assert rows(fixture_dockerfile.evidence) == [
        (5, "docker", "node", "20-alpine", "build", ["image-tag"]),
        (7, "node", "pnpm", "9.1.0", "runtime", ["dockerfile", "global"]),
        (8, "node", "serve", "", "runtime", ["dockerfile", "global"]),
        (9, "node", "typescript", "~5.6.0", "dev", ["dockerfile"]),
        (11, "docker", "python", "3.12-slim", "runtime", ["image-tag"]),
        (17, "python", "uvicorn", "==0.30.6", "runtime", ["dockerfile"]),
        (18, "python", "gunicorn", "", "runtime", ["dockerfile"]),
        (24, "docker", "nginx", "1.27", "build", ["image-digest", "service", "copy-from"]),
        (25, "python", "httpx", ">=0.27", "runtime", ["dockerfile"]),
    ]


def test_dockerfile_fixture_details(fixture_dockerfile) -> None:
    """Digest kept as ref; -r/-c become links; one apt-get RUN line counted; no issues."""
    nginx = fixture_dockerfile.evidence[7]
    assert (nginx.kind, nginx.ref, nginx.source_type) == ("infrastructure", DIGEST, "dockerfile")
    assert nginx.location == f"nginx:1.27@{DIGEST}"
    assert fixture_dockerfile.links == [
        FileLink("Dockerfile", 15, "requirements.txt", "pip -r"),
        FileLink("Dockerfile", 15, "constraints.txt", "pip -c"),
    ]
    assert fixture_dockerfile.os_package_lines == 1
    assert fixture_dockerfile.issues == []
    declared = [item for item in fixture_dockerfile.evidence if item.kind == "declared"]
    assert {item.source_type for item in declared} == {"dockerfile"}


# --- the Compose fixture ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_compose() -> docker.DockerFileResult:
    """tests/fixtures/docker/docker-compose.yml."""
    return compose((FIXTURES / "docker-compose.yml").read_text())


def test_compose_fixture_gives_images(fixture_compose) -> None:
    """Services with 'image:' only; '${POSTGRES_TAG:-16}' uses its default; a tag hidden in a
    variable with no default is 'env-var'; a registry port is not a tag."""
    assert rows(fixture_compose.evidence) == [
        (10, "docker", "postgres", "16", "runtime", ["image-tag", "service"]),
        (12, "docker", "docker.io/library/redis", "", "runtime", ["image-untagged", "service"]),
        (14, "docker", "traefik", "latest", "runtime", ["image-latest", "service"]),
        (16, "docker", "ghcr.io/acme/worker", "", "runtime", ["image-digest"]),
        (18, "docker", "localhost:5000/search", "", "runtime", ["env-var"]),
    ]
    assert {item.source_type for item in fixture_compose.evidence} == {"compose"}


def test_compose_fixture_links_and_issues(fixture_compose) -> None:
    """'build:' → a link to the Dockerfile (its 'image:' is the built image's name, skipped);
    an image named by an unknown variable and 'extends' are reported."""
    assert fixture_compose.links == [
        FileLink("docker-compose.yml", 3, "backend/Dockerfile.prod", "compose build"),
        FileLink("docker-compose.yml", 8, "frontend/Dockerfile", "compose build"),
    ]
    assert codes(fixture_compose) == ["UNRESOLVED_VARIABLE", "COMPOSE_REFERENCE_NOT_FOLLOWED"]
    assert "${REGISTRY}/thing:1.0" in fixture_compose.issues[0].message
    assert fixture_compose.issues[0].severity == "info"


# --- image references -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "image"),
    [
        ("python", ImageRef("python", "", "")),
        ("python:3.13-slim", ImageRef("python", "3.13-slim", "")),
        ("ghcr.io/org/app:1.2", ImageRef("ghcr.io/org/app", "1.2", "")),
        ("localhost:5000/app", ImageRef("localhost:5000/app", "", "")),
        ("localhost:5000/app:2", ImageRef("localhost:5000/app", "2", "")),
        ("app@sha256:ab", ImageRef("app", "", "sha256:ab")),
        ("app:1@sha256:ab", ImageRef("app", "1", "sha256:ab")),
        ("", None),
        ("@sha256:ab", None),
    ],
)
def test_split_image(reference: str, image: ImageRef | None) -> None:
    """Name, tag and digest; a ':' before the last '/' is a registry port."""
    assert split_image(reference) == image


@pytest.mark.parametrize(
    ("text", "values", "result"),
    [
        ("${A}", {"A": "1"}, ("1", True)),
        ("$A-x", {"A": "1"}, ("1-x", True)),
        ("${A}", {}, ("${A}", False)),
        ("${A}", {"A": None}, ("${A}", False)),
        ("${A:-d}", {}, ("d", True)),
        ("${A:-d}", {"A": ""}, ("d", True)),
        ("${A-d}", {"A": ""}, ("", True)),
        ("${A-d}", {}, ("d", True)),
        ("${A:+alt}", {"A": "1"}, ("alt", True)),
        ("${A:+alt}", {}, ("", True)),
        ("${A:?missing}", {}, ("${A:?missing}", False)),
        ("${A:?missing}", {"A": "1"}, ("1", True)),
        ("$$HOME", {}, ("$HOME", True)),
        ("no variables", {}, ("no variables", True)),
    ],
)
def test_substitute(text: str, values: dict, result: tuple[str, bool]) -> None:
    """Shell-style variables; unknown ones stay as written and make the result 'not known'."""
    assert substitute(text, values) == result


@pytest.mark.parametrize(
    ("name", "service"),
    [
        ("postgres", True),
        ("docker.io/library/redis", True),
        ("bitnami/redis", True),
        ("ghcr.io/acme/postgres", True),
        ("NGINX", True),
        ("python", False),
        ("acme/api", False),
    ],
)
def test_is_service(name: str, service: bool) -> None:
    """data/services.yaml; Docker Hub prefixes ignored; the last name part counts too."""
    assert is_service(name) is service


# --- Dockerfile structure ---------------------------------------------------------------------


def test_continuations_and_comments_inside_them() -> None:
    """Lines ending in '\\' are joined; a comment inside the instruction is skipped."""
    found = instructions("FROM a\nRUN one \\\n# note\n    two\n")
    assert [(item.first, item.last, item.keyword, item.arguments) for item in found] == [
        (1, 1, "FROM", "a"),
        (2, 4, "RUN", "one two"),
    ]


def test_escape_directive_changes_the_continuation_character() -> None:
    """'# escape=`' (Windows Dockerfiles): '`' continues a line and '\\' is ordinary."""
    found = instructions("# escape=`\nFROM a\nRUN pip install `\n  flask\nRUN dir c:\\\n")
    assert [item.arguments for item in found] == ["a", "pip install flask", "dir c:\\"]


def test_a_file_that_ends_mid_instruction_keeps_it() -> None:
    """The last continued instruction is kept even without its final line."""
    found = instructions("FROM a\nRUN pip install \\\n  flask \\\n")
    assert [(item.first, item.last, item.arguments) for item in found][-1] == (
        2,
        3,
        "pip install flask",
    )


def test_from_scratch_and_stage_references_are_not_images() -> None:
    """'FROM scratch' is empty; 'FROM builder' and 'COPY --from=0/builder' name stages."""
    result = dockerfile(
        "FROM golang:1.23 AS builder\n"
        "FROM scratch AS small\n"
        "FROM builder AS again\n"
        "COPY --from=0 /a /b\n"
        "COPY --from=builder /a /b\n"
        "FROM small\n"
    )
    assert rows(result.evidence) == [(1, "docker", "golang", "1.23", "build", ["image-tag"])]


def test_final_stage_on_an_earlier_stage_makes_its_image_runtime() -> None:
    """The image under the last stage runs the app, even when reached through stage names."""
    result = dockerfile("FROM node:20 AS deps\nFROM deps AS build\nFROM build\n")
    assert [(item.raw_name, item.scope) for item in result.evidence] == [("node", "runtime")]


def test_args_after_the_first_from_do_not_reach_from_lines() -> None:
    """Only ARGs before the first FROM can be used in FROM (Docker's rule)."""
    result = dockerfile("ARG A=1\nFROM x:${A}\nARG B=2\nFROM y:${B}\n")
    assert [(item.raw_name, item.version_spec, item.tags) for item in result.evidence] == [
        ("x", "1", ["image-tag"]),
        ("y", "", ["env-var"]),
    ]


def test_unknown_variables_in_from() -> None:
    """In the tag: version unknown (env-var). In the name: the image can't be identified.

    The unreadable last stage has no image, so python stays a build-stage image."""
    result = dockerfile('ARG TAG\nARG IMAGE\nFROM python:${TAG}\nFROM ${IMAGE}:1 AS x\nARG Q="z"\n')
    assert rows(result.evidence) == [(3, "docker", "python", "", "build", ["env-var"])]
    assert result.evidence[0].location == "python:${TAG}"
    assert codes(result) == ["UNRESOLVED_VARIABLE"]
    assert "Line 4" in result.issues[0].message


def test_from_flags_and_lowercase_keywords() -> None:
    """'--platform=…' is skipped; keywords and 'as' are case-insensitive."""
    result = dockerfile("from --platform=$TARGETPLATFORM alpine:3.20 as base\nfrom BASE\n")
    assert [(item.raw_name, item.scope) for item in result.evidence] == [("alpine", "runtime")]


def test_from_without_an_image_is_malformed() -> None:
    """'FROM' alone (or only flags) can't be read."""
    result = dockerfile("FROM --platform=linux/amd64\n")
    assert result.evidence == []
    assert codes(result) == ["MALFORMED_LINE"]


def test_copy_from_with_an_unknown_variable() -> None:
    """'COPY --from=${IMG}' hides the image: reported, nothing listed."""
    result = dockerfile("FROM a\nCOPY --from=${IMG} /x /y\nADD --from=b:2 /x /y\n")
    assert [item.raw_name for item in result.evidence] == ["a", "b"]
    assert codes(result) == ["UNRESOLVED_VARIABLE"]


# --- RUN installs -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "installer", "rest"),
    [
        (["pip", "install", "x"], "pip", ["x"]),
        (["pip3.12", "install", "x"], "pip", ["x"]),
        (["/usr/bin/pip3", "install", "x"], "pip", ["x"]),
        (["python3", "-m", "pip", "install", "x"], "pip", ["x"]),
        (["uv", "pip", "install", "--system", "x"], "pip", ["--system", "x"]),
        (["sudo", "PIP_NO_CACHE=1", "pip", "install", "x"], "pip", ["x"]),
        (["npm", "i", "x"], "npm", ["x"]),
        (["npm", "add", "x"], "npm", ["x"]),
        (["yarn", "add", "x"], "npm", ["x"]),
        (["yarn", "global", "add", "x"], "npm", ["-g", "x"]),
        (["pnpm", "install", "x"], "npm", ["x"]),
        (["apt-get", "-y", "install", "curl"], "os", []),
        (["apk", "add", "--no-cache", "curl"], "os", []),
        (["apt-get", "update"], None, []),
        (["pip", "download", "x"], None, []),
        (["npm", "ci"], None, []),
        ([], None, []),
    ],
)
def test_find_installer(words: list[str], installer: str | None, rest: list[str]) -> None:
    """Which tool installs packages, and the words after its install word."""
    assert find_installer(words) == (installer, rest)


@pytest.mark.parametrize(
    ("arguments", "command"),
    [
        ('["pip", "install", "x"]', "pip install x"),
        ("[not json", "[not json"),
        ('["pip", {"a": 1}]', "pip {'a': 1}"),
        ('{"a": 1}', '{"a": 1}'),
        ("--mount=type=cache,target=/c --network=none pip install x", "pip install x"),
    ],
)
def test_run_command(arguments: str, command: str) -> None:
    """Exec form is joined; broken JSON is read as shell form; RUN flags are removed."""
    assert run_command(arguments) == command


def test_pip_options_and_file_links() -> None:
    """'--requirement=f' and '-rf' link; value options and paths are skipped."""
    result = dockerfile(
        "FROM a\n"
        "RUN pip install --requirement=req/a.txt -rreq/b.txt --constraint=c.txt "
        "-i https://pypi.example/simple --upgrade ./local /tmp/x.tar.gz 'rich>=13'\n"
    )
    assert [(link.target, link.how) for link in result.links] == [
        ("req/a.txt", "pip -r"),
        ("req/b.txt", "pip -r"),
        ("c.txt", "pip -c"),
    ]
    assert [(item.raw_name, item.version_spec) for item in result.evidence[1:]] == [
        ("rich", ">=13")
    ]


def test_pip_problems_are_reported() -> None:
    """A package hidden in a variable, or one pip couldn't read, is an issue, not a row."""
    result = dockerfile('FROM a\nRUN pip install $EXTRA "flask["\n')
    assert result.evidence[1:] == []
    assert codes(result) == ["UNRESOLVED_VARIABLE", "MALFORMED_LINE"]


def test_pip_r_with_nothing_after_it_is_skipped() -> None:
    """A dangling '-r' links nothing and is not a package."""
    result = dockerfile("FROM a\nRUN pip install -r\n")
    assert (result.links, result.evidence[1:], result.issues) == ([], [], [])


def test_npm_installs() -> None:
    """Aliases, git sources and dist tags are read like package.json specs; problems reported."""
    result = dockerfile(
        "FROM node\n"
        "RUN npm install --tag next --save-dev lodash@npm:lodash-es@4 "
        "github:user/repo#v1 left-pad@%%% $TOOL https://x.org/a.tgz zx@latest\n"
    )
    found = [
        (item.raw_name, item.alias, item.version_spec, item.scope, item.tags)
        for item in result.evidence[1:]
    ]
    assert found == [
        ("lodash-es", "lodash", "4", "dev", ["dockerfile", "alias"]),
        ("github:user/repo#v1", "", "", "dev", ["dockerfile"]),
        ("zx", "", "", "dev", ["dockerfile", "dist-tag"]),
    ]
    assert codes(result) == ["MALFORMED_LINE", "UNRESOLVED_VARIABLE"]


def test_install_words_are_found_on_their_own_line() -> None:
    """Each package points at the physical line it is written on; else the first line."""
    result = dockerfile('FROM a\nRUN pip install \\\n    flask \\\n    "re""quests"\n')
    assert [(item.raw_name, item.line) for item in result.evidence[1:]] == [
        ("requests", 2),  # written as "re""quests": not found as typed, so the first line
        ("flask", 3),
    ]


def test_os_packages_are_counted_once_per_run_line() -> None:
    """Two installers in one RUN line count once; nothing is listed for them."""
    result = dockerfile("FROM a\nRUN apt-get install -y a && apk add b\nRUN yum install c\n")
    assert (result.os_package_lines, len(result.evidence)) == (2, 1)


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        (".", True),
        ("./pkg", True),
        ("/tmp/x", True),
        ("~/x", True),
        ("https://e.org/x", True),
        ("file:../x", True),
        ("pkg-1.0.WHL", True),
        ("flask", False),
        ("@scope/pkg", False),
    ],
)
def test_is_path_or_url(word: str, expected: bool) -> None:
    """Paths, URLs and archives are not package names."""
    assert is_path_or_url(word) is expected


# --- Compose edge cases -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["services: [\n", "- just\n- a list\n"],
)
def test_broken_compose_files(text: str) -> None:
    """Broken YAML, or YAML that is not a mapping → one MALFORMED_FILE issue."""
    result = compose(text)
    assert (result.evidence, codes(result)) == ([], ["MALFORMED_FILE"])


def test_compose_odd_shapes_are_skipped() -> None:
    """No services section, a service that is not a mapping, an image that is not text."""
    assert compose("version: '3'\n").evidence == []
    result = compose("services:\n  a: just text\n  b:\n    image: 5\n  c:\n    ports: []\n")
    assert (result.evidence, result.links, result.issues) == ([], [], [])


@pytest.mark.parametrize(
    ("build", "target"),
    [
        ("build: .", "deploy/Dockerfile"),
        ("build: ../api", "api/Dockerfile"),
        ("build: {}", "deploy/Dockerfile"),
        ("build: {dockerfile: ../Dockerfile.ci}", "Dockerfile.ci"),
        ("build: {context: 'https://github.com/a/b.git#main'}", None),
        ("build: {dockerfile_inline: 'FROM alpine'}", None),
        ("build: {context: [1]}", None),
        ("build: {dockerfile: [1]}", None),
        ("build: [1, 2]", None),
    ],
)
def test_compose_build_links(build: str, target: str | None) -> None:
    """Build paths are relative to the Compose file's folder; remote or inline builds give none."""
    result = compose(f"services:\n  app:\n    {build}\n", "deploy/compose.yaml")
    assert [link.target for link in result.links] == ([target] if target else [])
    assert result.evidence == []


def test_compose_include_is_reported() -> None:
    """'include:' points at other Compose files, which are not followed from here."""
    result = compose("include:\n  - other.yml\nservices:\n  db:\n    image: mysql:8\n")
    assert [item.raw_name for item in result.evidence] == ["mysql"]
    assert codes(result) == ["COMPOSE_REFERENCE_NOT_FOLLOWED"]


def test_compose_image_lines_are_redacted() -> None:
    """A password in a private registry URL never reaches the output."""
    result = compose("services:\n  a:\n    image: https://u:secret@reg.example/app:1\n")
    assert "secret" not in result.evidence[0].line_text
    assert "secret" not in result.evidence[0].location


def test_unbalanced_quotes_fall_back_to_spaces() -> None:
    """A RUN line with an unclosed quote is split on spaces, so its packages are still read."""
    result = dockerfile("FROM a\nRUN pip install rich && echo 'unclosed\n")
    assert [item.raw_name for item in result.evidence] == ["a", "rich"]
