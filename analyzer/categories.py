"""Category and purpose of a dependency (spec 5.10): *what kind* of thing it is.

The first rule that fits wins:

| Condition                                              | Category         |
|--------------------------------------------------------|------------------|
| on data/frameworks.yaml                                | framework        |
| type definitions (@types/x, types-x, x-stubs)          | type definitions |
| an image named by a Dockerfile (FROM, COPY --from)     | container image  |
| an image on data/services.yaml (tag "service")         | service          |
| any other image (Compose)                              | container image  |
| on data/tools.yaml (a name or a plugin pattern)        | tool             |
| imported, not declared, and no rule matched its name   | unknown          |
| everything else                                        | library          |

purpose = the main scope + the category, e.g. "runtime framework" or "dev tool".
"""

import fnmatch
import functools
from pathlib import Path

import yaml

from analyzer.models import Evidence
from analyzer.normalize import normalize_name

DATA = Path(__file__).resolve().parents[1] / "data"
FRAMEWORKS_FILE = DATA / "frameworks.yaml"
TOOLS_FILE = DATA / "tools.yaml"
FRAMEWORK = "framework"
TYPE_DEFINITIONS = "type definitions"
CONTAINER_IMAGE = "container image"
SERVICE = "service"
TOOL = "tool"
UNKNOWN = "unknown"
LIBRARY = "library"
# the scope shown in 'purpose' when a dependency has several: the first one in this order
SCOPE_ORDER = ("runtime", "runtime (inferred)", "optional", "peer", "build", "dev", "test")


@functools.cache
def frameworks(ecosystem: str) -> frozenset[str]:
    """The normalized framework names of one ecosystem, from data/frameworks.yaml."""
    data = yaml.safe_load(FRAMEWORKS_FILE.read_text(encoding="utf-8")) or {}
    return frozenset(normalize_name(name, ecosystem) for name in data.get(ecosystem) or [])


@functools.cache
def tools(ecosystem: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """(names, plugin patterns) of the tools of one ecosystem, from data/tools.yaml."""
    data = (yaml.safe_load(TOOLS_FILE.read_text(encoding="utf-8")) or {}).get(ecosystem) or {}
    names = frozenset(normalize_name(name, ecosystem) for name in data.get("names") or [])
    return names, tuple(str(pattern).lower() for pattern in data.get("patterns") or [])


def stub_base(name: str, ecosystem: str) -> str | None:
    """The package a type-definition package describes: '@types/react' → react,
    '@types/babel__core' → @babel/core, 'types-requests' and 'requests-stubs' → requests."""
    if ecosystem == "node" and name.startswith("@types/"):
        base = name.removeprefix("@types/")
        return "@" + base.replace("__", "/", 1) if "__" in base else base
    if ecosystem == "python" and name.startswith("types-"):
        return name.removeprefix("types-")
    if ecosystem == "python" and name.endswith("-stubs"):
        return name.removesuffix("-stubs")
    return None


def is_tool(name: str, ecosystem: str) -> bool:
    """True if name is on data/tools.yaml by name or matches one of its plugin patterns."""
    names, patterns = tools(ecosystem)
    return name in names or any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def category_of(name: str, ecosystem: str, items: list[Evidence], uncertain: bool) -> str:
    """The category of one dependency (normalized name) from the table in the module docstring.

    uncertain: the package was imported, not declared, and its name only assumed.
    """
    if ecosystem == "docker":
        from_dockerfile = any(
            item.kind == "infrastructure" and item.source_type == "dockerfile" for item in items
        )
        if not from_dockerfile and any("service" in item.tags for item in items):
            return SERVICE
        return CONTAINER_IMAGE
    if name in frameworks(ecosystem):
        return FRAMEWORK
    if stub_base(name, ecosystem) is not None:
        return TYPE_DEFINITIONS
    if is_tool(name, ecosystem):
        return TOOL
    return UNKNOWN if uncertain else LIBRARY


def main_scope(scopes: list[str]) -> str:
    """The scope that best says when a dependency is needed: runtime before dev, and so on."""
    for scope in SCOPE_ORDER:
        if scope in scopes:
            return scope
    return scopes[0] if scopes and scopes[0] else "runtime"


def purpose_of(scopes: list[str], category: str) -> str:
    """'runtime framework', 'dev tool', 'build container image', ..."""
    return f"{main_scope(scopes)} {category}"
