"""Parsers for Dockerfiles and Compose files (spec 5.7). Nothing is built or run.

Container images are dependencies too: 'FROM python:3.13-slim' in a Dockerfile, or
'image: postgres:16' in a Compose file. Each becomes 'infrastructure' Evidence with ecosystem
"docker". An image reference has three parts: name ('python'), tag ('3.13-slim', a label that
can be moved) and digest ('sha256:…', a fingerprint that can't change).

A Dockerfile can also install packages: 'RUN pip install flask==3.0' or 'RUN npm install -g pm2'
become ordinary 'declared' Evidence (ecosystem python / node, tag "dockerfile").
'pip install -r requirements.txt' and a Compose 'build:' only point at another file: they are
recorded as FileLinks. OS packages (apt-get, apk, ...) are out of scope and only counted.
"""

import functools
import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from analyzer.models import Evidence, FileLink, Issue, Project
from analyzer.normalize import normalize_image_name
from analyzer.parsers import npm_spec
from analyzer.parsers.common import (
    load_yaml,
    malformed_file_issue,
    redact,
    requirement_evidence,
    yaml_lines,
)

DOCKERFILE = "dockerfile"
COMPOSE = "compose"
SERVICES_FILE = Path(__file__).resolve().parents[2] / "data" / "services.yaml"
VARIABLE = re.compile(
    r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)
ESCAPE_DIRECTIVE = re.compile(r"^#\s*escape\s*=\s*(\S)\s*$", re.IGNORECASE)
COMMAND_SEPARATORS = re.compile(r"&&|\|\||;|\|")
ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PIP = re.compile(r"^pip(?:3(?:\.\d+)?)?$")
PYTHON = re.compile(r"^python(?:3(?:\.\d+)?)?$")
PIP_VALUE_OPTIONS = frozenset(
    {
        "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target",
        "--prefix", "--root", "--platform", "--python-version", "--implementation", "--abi",
        "--trusted-host", "--cache-dir", "--src", "--upgrade-strategy", "--progress-bar",
        "--log", "--timeout", "--retries", "--exists-action", "--global-option",
        "--config-settings", "-C", "--python",
    }
)  # fmt: skip
NPM_VALUE_OPTIONS = frozenset({"--registry", "--prefix", "--cache", "--userconfig", "--tag"})
OS_INSTALLERS = {
    "apt-get": "install",
    "apt": "install",
    "apk": "add",
    "yum": "install",
    "dnf": "install",
    "microdnf": "install",
    "zypper": "install",
}
ARCHIVES = (".whl", ".tar.gz", ".tgz", ".zip")


@dataclass
class DockerFileResult:
    """What one Docker file gave: clues, problems, links to other files, OS-package lines."""

    evidence: list[Evidence] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    links: list[FileLink] = field(default_factory=list)
    os_package_lines: int = 0


# --- images -----------------------------------------------------------------------------------


@dataclass
class ImageRef:
    """'ghcr.io/org/app:1.2@sha256:ab…' → name 'ghcr.io/org/app', tag '1.2', digest 'sha256:ab…'."""

    name: str
    tag: str
    digest: str


def split_image(reference: str) -> ImageRef | None:
    """Split an image reference; a ':' before the last '/' is a registry port, not a tag."""
    name, _, digest = reference.strip().partition("@")
    tag = ""
    colon, slash = name.rfind(":"), name.rfind("/")
    if colon > slash:
        name, tag = name[:colon], name[colon + 1 :]
    return ImageRef(name, tag, digest) if name else None


def image_tags(image: ImageRef) -> list[str]:
    """How fixed the version is (digest / tag / latest / none), plus 'service' if well known."""
    if image.digest:
        tags = ["image-digest"]
    elif image.tag and image.tag != "latest":
        tags = ["image-tag"]
    elif image.tag == "latest":
        tags = ["image-latest"]
    else:
        tags = ["image-untagged"]
    if is_service(image.name):
        tags.append("service")
    return tags


@functools.cache
def known_services() -> frozenset[str]:
    """data/services.yaml, read once."""
    data = yaml.safe_load(SERVICES_FILE.read_text(encoding="utf-8")) or {}
    return frozenset(normalize_image_name(str(name)) for name in data.get("services", []))


def is_service(name: str) -> bool:
    """True for a well-known service image; the last part of the name counts too."""
    normalized = normalize_image_name(name)
    services = known_services()
    return normalized in services or normalized.rsplit("/", 1)[-1] in services


def image_evidence(
    written: str,
    values: dict[str, str | None],
    scope: str,
    path: str,
    line: int,
    line_text: str,
    project: Project,
    extra_tags: tuple[str, ...] = (),
) -> tuple[Evidence | None, Issue | None]:
    """One 'infrastructure' Evidence for an image reference (variables filled in from values).

    A variable we can't fill in inside the tag leaves the version unknown (tag "env-var"); one
    inside the name means the image can't be identified (UNRESOLVED_VARIABLE issue).
    """
    reference, known = substitute(written, values)
    image = split_image(reference)
    if image is None or "$" in image.name:
        return None, variable_issue(path, line, written, "the image")
    tags = image_tags(image) if known else ["env-var", *image_tags(image)[1:]]
    return Evidence(
        kind="infrastructure",
        raw_name=image.name,
        version_spec=image.tag if known else "",
        file_path=path,
        line=line,
        line_text=redact(line_text),
        project_id=project.id,
        scope=scope,
        source_type=DOCKERFILE if path_is_dockerfile(path) else COMPOSE,
        tags=[*tags, *extra_tags],
        location=redact(reference),
        ref=image.digest if known else "",
        ecosystem="docker",
    ), None


def path_is_dockerfile(path: str) -> bool:
    """Dockerfile, Dockerfile.dev, api.dockerfile (anything that is not a Compose YAML file)."""
    return not path.lower().endswith((".yml", ".yaml"))


def substitute(text: str, values: dict[str, str | None]) -> tuple[str, bool]:
    """Fill in ${VAR}, $VAR, ${VAR:-default}, ${VAR-default}, ${VAR:+alt}, ${VAR:?err}; '$$' → '$'.

    values maps a name to its value (None: declared without a value). Returns the text and
    whether every variable could be filled in; unknown ones are left as written.
    """
    known = True

    def fill(match: re.Match[str]) -> str:
        nonlocal known
        if match.group(0) == "$$":
            return "$"
        name = match.group(1) or match.group(4)
        operator, word = match.group(2), match.group(3) or ""
        value = values.get(name)
        if operator in (":-", "-"):
            empty_counts = operator == ":-"
            return value if value is not None and (value or not empty_counts) else word
        if operator in (":+", "+"):
            return word if value else ""
        if value is None:
            known = False
            return match.group(0)
        return value

    return VARIABLE.sub(fill, text), known


# --- Dockerfile -------------------------------------------------------------------------------


@dataclass
class Instruction:
    """One Dockerfile instruction after joining continued lines: 'RUN pip install \\ flask'."""

    first: int  # 1-based line where it starts
    last: int
    keyword: str  # upper case: FROM, RUN, ...
    arguments: str


def parse_dockerfile(path: str, text: str, project: Project) -> DockerFileResult:
    """Read a Dockerfile: images from FROM and COPY --from, packages from RUN installs."""
    result = DockerFileResult()
    lines = text.splitlines()
    global_args: dict[str, str | None] = {}
    stages: dict[str, Evidence | None] = {}  # stage name → its base image clue
    images: list[Evidence] = []
    final: Evidence | None = None
    seen_from = False
    for instruction in instructions(text):
        keyword, arguments = instruction.keyword, instruction.arguments
        line_text = lines[instruction.first - 1].strip()
        if keyword == "ARG" and not seen_from:
            global_args.update(read_args(arguments))
        elif keyword == "FROM":
            seen_from = True
            final = read_from(arguments, global_args, stages, images, instruction, path,
                              line_text, project, result)  # fmt: skip
        elif keyword in ("COPY", "ADD"):
            copy_from(arguments, stages, instruction, path, line_text, project, result)
        elif keyword == "RUN":
            read_run(arguments, instruction, lines, path, project, result)
    if final is not None:
        final.scope = "runtime"  # the last stage is what runs; earlier stages only build it
    result.evidence = sorted(images + result.evidence, key=lambda item: item.line)
    return result


def instructions(text: str) -> list[Instruction]:
    """Join continued lines (ending in the escape character, '\\' unless '# escape=`' says so);
    skip blank lines and comments, also comments inside a continued instruction."""
    lines = text.splitlines()
    escape = "\\"
    for line in lines:
        directive = ESCAPE_DIRECTIVE.match(line.strip())
        if directive is None:
            break
        escape = directive.group(1)
    found: list[Instruction] = []
    parts: list[str] = []
    first = 0
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not parts:
            first = number
        if stripped.endswith(escape):
            parts.append(stripped[: -len(escape)].strip())
            continue
        parts.append(stripped)
        found.append(make_instruction(first, number, " ".join(parts)))
        parts = []
    if parts:  # the file ended in the middle of a continued instruction
        found.append(make_instruction(first, len(lines), " ".join(parts)))
    return found


def make_instruction(first: int, last: int, text: str) -> Instruction:
    """Split 'from python:3.13 AS base' into keyword 'FROM' and its arguments."""
    keyword, _, arguments = text.partition(" ")
    return Instruction(first, last, keyword.upper(), arguments.strip())


def read_args(arguments: str) -> dict[str, str | None]:
    """'ARG A=1 B="two" C' → {'A': '1', 'B': 'two', 'C': None} (C has no default)."""
    values: dict[str, str | None] = {}
    for token in split_words(arguments):
        name, equals, value = token.partition("=")
        values[name] = value if equals else None
    return values


def read_from(
    arguments: str,
    global_args: dict[str, str | None],
    stages: dict[str, Evidence | None],
    images: list[Evidence],
    instruction: Instruction,
    path: str,
    line_text: str,
    project: Project,
    result: DockerFileResult,
) -> Evidence | None:
    """'FROM [--platform=…] image [AS name]' → an image clue (scope 'build' until known final).

    Returns the image clue the stage stands on: for 'FROM builder' (an earlier stage) that is
    the earlier stage's base image; for 'FROM scratch' (an empty image) nothing.
    """
    words = [word for word in arguments.split() if not word.startswith("--")]
    if not words:
        problem = "FROM needs an image"
        result.issues.append(dockerfile_issue(path, instruction.first, line_text, problem))
        return None
    written = words[0]
    stage = words[2].lower() if len(words) >= 3 and words[1].lower() == "as" else None
    base: Evidence | None = None
    if written.lower() in stages:
        base = stages[written.lower()]  # an earlier stage, not a new dependency
    elif written.lower() != "scratch":
        evidence, issue = image_evidence(
            written, global_args, "build", path, instruction.first, line_text, project
        )
        if issue is not None:
            result.issues.append(issue)
        if evidence is not None:
            images.append(evidence)
            base = evidence
    if stage is not None:
        stages[stage] = base
    return base


def copy_from(
    arguments: str,
    stages: dict[str, Evidence | None],
    instruction: Instruction,
    path: str,
    line_text: str,
    project: Project,
    result: DockerFileResult,
) -> None:
    """'COPY --from=nginx:1.27 …' copies files out of another image: an image clue (owner
    decision). '--from=builder' or '--from=0' name a stage of this file and are skipped."""
    for word in arguments.split():
        if not word.startswith("--from="):
            continue
        source = word.removeprefix("--from=")
        if source.lower() in stages or source.isdigit():
            return
        evidence, issue = image_evidence(
            source, {}, "build", path, instruction.first, line_text, project, ("copy-from",)
        )
        result.evidence.extend([evidence] if evidence else [])
        result.issues.extend([issue] if issue else [])


def read_run(
    arguments: str,
    instruction: Instruction,
    lines: list[str],
    path: str,
    project: Project,
    result: DockerFileResult,
) -> None:
    """Packages installed by a RUN instruction (pip / npm / yarn / pnpm); OS installs counted."""
    command = run_command(arguments)
    os_install = False
    for words in simple_commands(command):
        installer, rest = find_installer(words)
        if installer == "pip":
            read_pip(rest, instruction, lines, path, project, result)
        elif installer == "npm":
            read_npm(rest, instruction, lines, path, project, result)
        elif installer == "os":
            os_install = True
    result.os_package_lines += int(os_install)


def run_command(arguments: str) -> str:
    """The shell command of RUN: the exec form '["pip", "install", "x"]' is joined; RUN flags
    such as '--mount=type=cache,target=/root/.cache' are removed."""
    if arguments.startswith("["):
        try:
            parts = json.loads(arguments)
        except json.JSONDecodeError:
            parts = None
        if isinstance(parts, list):
            return " ".join(str(part) for part in parts)
    words = arguments.split(" ")
    while words and words[0].startswith("--"):
        words.pop(0)
    return " ".join(words)


def simple_commands(command: str) -> list[list[str]]:
    """Split 'a && b; c | d' into word lists, quotes removed ('"flask>=2"' → 'flask>=2')."""
    return [split_words(part) for part in COMMAND_SEPARATORS.split(command) if part.strip()]


def split_words(text: str) -> list[str]:
    """Shell-like word splitting; falls back to plain spaces on unbalanced quotes."""
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def find_installer(words: list[str]) -> tuple[str | None, list[str]]:
    """Which installer a simple command runs, and the words after its 'install' word.

    pip / pip3 / python -m pip / uv pip + install → 'pip'; npm install|i|add, yarn [global] add,
    pnpm add|install|i → 'npm'; apt-get / apk / yum / dnf ... install → 'os'.
    """
    words = [word for word in words if not ENV_ASSIGNMENT.match(word) and word != "sudo"]
    names = [posixpath.basename(word) for word in words]
    for index, name in enumerate(names):
        after = names[index + 1 : index + 4]
        if PIP.match(name) and after[:1] == ["install"]:
            return "pip", words[index + 2 :]
        if PYTHON.match(name) and after == ["-m", "pip", "install"]:
            return "pip", words[index + 4 :]
        if name == "uv" and after[:2] == ["pip", "install"]:
            return "pip", words[index + 3 :]
        if name == "npm" and after[:1] in (["install"], ["i"], ["add"]):
            return "npm", words[index + 2 :]
        if name == "yarn" and after[:2] == ["global", "add"]:
            return "npm", ["-g", *words[index + 3 :]]
        if name in ("yarn", "pnpm") and after[:1] in (["add"], ["install"], ["i"]):
            return "npm", words[index + 2 :]
        if name in OS_INSTALLERS and OS_INSTALLERS[name] in after[:3]:
            return "os", []
    return None, []


def read_pip(
    words: list[str],
    instruction: Instruction,
    lines: list[str],
    path: str,
    project: Project,
    result: DockerFileResult,
) -> None:
    """pip install arguments: packages → Evidence; -r / -c files → FileLinks; options skipped."""
    index = 0
    while index < len(words):
        word = words[index]
        link = pip_file_option(words, index)
        if link is not None:
            how, target, used = link
            line = word_line(target, instruction, lines)
            result.links.append(FileLink(path, line, target, how))
            index += used
            continue
        if word in PIP_VALUE_OPTIONS or word in ("-e", "--editable"):
            index += 2  # the option and its value ('-e .' is a local folder)
            continue
        index += 1
        if word.startswith("-") or is_path_or_url(word):
            continue
        line = word_line(word, instruction, lines)
        if "$" in word:
            result.issues.append(variable_issue(path, line, word, "the package"))
            continue
        evidence, issue = requirement_evidence(
            word, path, line, lines[line - 1].strip(), project, "runtime", DOCKERFILE
        )
        if evidence is not None:
            evidence.ecosystem = "python"
            evidence.tags = ["dockerfile", *evidence.tags]
            result.evidence.append(evidence)
        if issue is not None:
            result.issues.append(issue)


def pip_file_option(words: list[str], index: int) -> tuple[str, str, int] | None:
    """'-r file', '--requirement=file', '-rfile' (and the same for -c) → (how, file, words used)."""
    word = words[index]
    for short, long, how in (("-r", "--requirement", "pip -r"), ("-c", "--constraint", "pip -c")):
        if word in (short, long) and index + 1 < len(words):
            return how, words[index + 1], 2
        if word.startswith(f"{long}="):
            return how, word.split("=", 1)[1], 1
        if word.startswith(short) and len(word) > 2 and not word.startswith("--"):
            return how, word[2:], 1
    return None


def read_npm(
    words: list[str],
    instruction: Instruction,
    lines: list[str],
    path: str,
    project: Project,
    result: DockerFileResult,
) -> None:
    """npm / yarn / pnpm arguments: 'express@4' → Evidence; -g → tag global; -D → scope dev."""
    flags = {word for word in words if word.startswith("-")}
    tags = ["dockerfile", *(["global"] if flags & {"-g", "--global"} else [])]
    scope = "dev" if flags & {"-D", "--save-dev", "--dev"} else "runtime"
    skip_next = False
    for word in words:
        if skip_next or word.startswith("-"):
            skip_next = word in NPM_VALUE_OPTIONS
            continue
        if is_path_or_url(word):
            continue
        line = word_line(word, instruction, lines)
        if "$" in word:
            result.issues.append(variable_issue(path, line, word, "the package"))
            continue
        at = word.find("@", 1)
        name, spec = (word[:at], word[at + 1 :]) if at > 0 else (word, "")
        info = npm_spec.classify(spec)
        if info.kind == npm_spec.INVALID:
            result.issues.append(
                dockerfile_issue(path, line, word, f"'{spec}' is not an npm version or range")
            )
            continue
        result.evidence.append(
            Evidence(
                kind="declared",
                raw_name=info.real_name or name,
                version_spec=info.version_spec,
                file_path=path,
                line=line,
                line_text=redact(lines[line - 1].strip()),
                project_id=project.id,
                scope=scope,
                source_type=DOCKERFILE,
                tags=[*tags, *info.tags],
                location=info.location,
                ref=info.ref,
                alias=name if info.real_name else "",
                requested=spec,
                ecosystem="node",
            )
        )


def is_path_or_url(word: str) -> bool:
    """'.', './pkg', '/tmp/x.whl', 'https://…', 'file:…' are not package names."""
    lower = word.lower()
    return (
        word.startswith((".", "/", "~"))
        or "://" in word
        or lower.startswith("file:")
        or lower.endswith(ARCHIVES)
    )


def word_line(word: str, instruction: Instruction, lines: list[str]) -> int:
    """The physical line (within the instruction) where word appears; else the first line."""
    for number in range(instruction.first, instruction.last + 1):
        if word in lines[number - 1]:
            return number
    return instruction.first


# --- Compose ----------------------------------------------------------------------------------


def parse_compose(path: str, text: str, project: Project) -> DockerFileResult:
    """Read a Compose file: each service's image, or a link to the Dockerfile it builds.

    A service with 'build:' builds its own image, so its 'image:' is only the name given to
    the result and is not a dependency (owner decision). Variables use their ${VAR:-default};
    .env files are never read.
    """
    result = DockerFileResult()
    try:
        data = load_yaml(text)
    except yaml.YAMLError as error:
        result.issues.append(malformed_file_issue(path, str(error).splitlines()[0]))
        return result
    if not isinstance(data, dict):
        result.issues.append(malformed_file_issue(path, "expected a YAML mapping at the top"))
        return result
    lines = yaml_lines(text)
    services = data.get("services")
    services = services if isinstance(services, dict) else {}
    for name, service in services.items():
        if not isinstance(service, dict):
            continue
        if service.get("build") is not None:
            link = build_link(path, service["build"], lines.line_of("services", str(name), "build"))
            result.links.extend([link] if link else [])
        elif isinstance(service.get("image"), str):
            line = lines.line_of("services", str(name), "image")
            evidence, issue = image_evidence(
                service["image"], {}, "runtime", path, line, lines.text_of(line), project
            )
            result.evidence.extend([evidence] if evidence else [])
            result.issues.extend([issue] if issue else [])
    if "include" in data or any(isinstance(s, dict) and "extends" in s for s in services.values()):
        result.issues.append(not_followed_issue(path))
    return result


def build_link(compose_path: str, build: object, line: int) -> FileLink | None:
    """'build: ./api' or {context, dockerfile} → a link to the Dockerfile (a path in the repo).

    A remote context (a git URL) or an inline Dockerfile gives no link.
    """
    if isinstance(build, str):
        context, dockerfile = build, "Dockerfile"
    elif (
        isinstance(build, dict)
        and isinstance(build.get("context", "."), str)
        and "dockerfile_inline" not in build
    ):
        context, dockerfile = build.get("context", "."), build.get("dockerfile", "Dockerfile")
    else:
        return None
    if "://" in context or not isinstance(dockerfile, str):
        return None
    folder = posixpath.dirname(compose_path)
    target = posixpath.normpath(posixpath.join(folder, context, dockerfile))
    return FileLink(compose_path, line, target, "compose build")


# --- issues -----------------------------------------------------------------------------------


def variable_issue(path: str, line: int, text: str, what: str) -> Issue:
    """Info issue: a variable we can't fill in hides the image or package."""
    return Issue(
        code="UNRESOLVED_VARIABLE",
        severity="info",
        file=path,
        message=f"Line {line}: '{redact(text)}' uses a variable with no known value, so {what} "
        "could not be identified exactly.",
        hint="Give the variable a default (ARG NAME=value, ${NAME:-value}) to have it analyzed.",
    )


def dockerfile_issue(path: str, line: int, text: str, problem: str) -> Issue:
    """MALFORMED_LINE for a Dockerfile line that can't be read."""
    return Issue(
        code="MALFORMED_LINE",
        severity="warning",
        file=path,
        message=f"Line {line}: could not read '{redact(text)}' ({problem}).",
        hint="Check the instruction's syntax.",
    )


def not_followed_issue(path: str) -> Issue:
    """Info issue: Compose 'include:' / 'extends:' point at other files, which are not read."""
    return Issue(
        code="COMPOSE_REFERENCE_NOT_FOLLOWED",
        severity="info",
        file=path,
        message=f"{path} uses 'include' or 'extends'; the files they point to are not read "
        "from here.",
        hint="Compose files found elsewhere in the repository are still analyzed on their own.",
    )
