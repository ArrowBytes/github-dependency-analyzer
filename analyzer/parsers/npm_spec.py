"""Understanding npm version specs (spec 5.6), the text after a package name in package.json.

A spec can be a version range ('^1.2.3'), one exact version ('1.2.3'), a moving label such as
'latest' (npm calls these "dist-tags"), a git repository, a local folder, an alias for another
package ('npm:real-name@1.0') and a few more forms. classify() sorts a spec into one of those
kinds without contacting any registry. npm ranges are checked with semantic_version.NpmSpec.
"""

import re
from dataclasses import dataclass, field

from semantic_version import NpmSpec, Version

from analyzer.parsers.common import FULL_SHA, strip_password

RANGE = "range"
EXACT = "exact"
UNBOUNDED = "unbounded"
GIT = "git"
LOCAL = "local"
WORKSPACE = "workspace"
UNKNOWN = "unknown"
INVALID = "invalid"

EXACT_VERSION = re.compile(r"^=?\s*v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$")
DIST_TAG = re.compile(r"^[A-Za-z][\w.-]*$")  # 'latest', 'next', 'beta'
GIT_PREFIXES = ("git+", "git://", "git@", "github:", "gitlab:", "bitbucket:", "gist:")
GITHUB_SHORTHAND = re.compile(r"^[\w.-]+/[\w.-]+(#.*)?$")  # 'user/repo' or 'user/repo#ref'
ALIAS = re.compile(r"^npm:((?:@[^/@\s]+/)?[^@\s]+)(?:@(.*))?$")  # npm:@scope/name@range


@dataclass
class SpecInfo:
    """What a spec means.

    version_spec is what goes into Evidence.version_spec: the range or exact version, and ''
    when there is no usable version (unbounded, git, local, ...). real_name is set for an
    alias ('npm:react@18' → 'react').
    """

    kind: str
    version_spec: str = ""
    tags: list[str] = field(default_factory=list)
    location: str = ""
    ref: str = ""
    real_name: str | None = None


def classify(spec: str) -> SpecInfo:
    """Sort one package.json spec into a kind; see the table in spec 5.6."""
    value = spec.strip()
    alias = ALIAS.match(value)
    if alias is not None:
        inner = classify(alias.group(2) or "")
        inner.real_name = alias.group(1)
        inner.tags = ["alias", *inner.tags]
        return inner
    if value.startswith("workspace:"):
        return SpecInfo(WORKSPACE, "", ["workspace"], value.removeprefix("workspace:"))
    if value.startswith(("file:", "link:")):
        return SpecInfo(LOCAL, "", ["local"], value.split(":", 1)[1])
    if value.startswith("catalog:"):
        return SpecInfo(UNKNOWN, "", ["catalog"], value)
    if value.startswith(GIT_PREFIXES) or GITHUB_SHORTHAND.match(value):
        return git_spec(value)
    if value.startswith(("http://", "https://")):
        return SpecInfo(UNKNOWN, "", ["url"], strip_password(value))
    if value in ("", "*", "x", "X", "latest"):
        return SpecInfo(UNBOUNDED, "", ["dist-tag"] if value == "latest" else [])
    exact = EXACT_VERSION.match(value)
    if exact is not None:
        return SpecInfo(EXACT, exact.group(1))
    if is_npm_range(value):
        return SpecInfo(RANGE, value)
    if DIST_TAG.match(value):
        return SpecInfo(UNBOUNDED, "", ["dist-tag"])
    return SpecInfo(INVALID)


def git_spec(value: str) -> SpecInfo:
    """A git dependency: 'github:u/r#ref', 'u/r#ref', 'git+https://host/u/r.git#ref'.

    The ref after '#' is a commit only when it is a full 40-character SHA; a branch, tag,
    'semver:^1.0' range or no ref at all can move, so it counts as a branch (owner decision).
    """
    location, _, ref = value.partition("#")
    location = strip_password(location.removeprefix("git+"))
    kind = "git-commit" if FULL_SHA.fullmatch(ref.lower()) else "git-branch"
    return SpecInfo(GIT, "", ["git", kind], location, ref)


def is_npm_range(value: str) -> bool:
    """True if npm would read value as a version range ('^1.2', '>=1 <2', '1.x', '1 || 2')."""
    try:
        NpmSpec(value)
    except ValueError:
        return False
    return True


def exact_version(spec: str) -> str | None:
    """The version if spec is one exact version like '1.2.3' (or '=v1.2.3'), else None."""
    match = EXACT_VERSION.match(spec.strip())
    return match.group(1) if match else None


def satisfies(version: str, spec: str) -> bool | None:
    """Does version fit the npm range spec? None when either one can't be read.

    Used by the reconciler (M9) to spot a lockfile version outside the declared range.
    """
    try:
        return NpmSpec(spec).match(Version(version.strip().removeprefix("v")))
    except ValueError:
        return None
