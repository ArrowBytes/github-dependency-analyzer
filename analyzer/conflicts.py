"""The conflict check of spec 5.10: do the version clues for one package in one project agree?

A *conflict* is either
- two exact versions that differ ('==1.0' in requirements.txt, '2.0' in poetry.lock), or
- an exact version (a lockfile entry or a pin) that does not fit a declared *range* (a rule
  such as '>=1,<2' or '^1.0').

Python ranges are checked with packaging.specifiers, npm ranges with semantic_version.NpmSpec
(parsers.npm_spec.satisfies). Two ranges are never compared with each other (owner decision).

Which clues take part (owner decisions):
- Python: a declaration with an environment marker ('foo==1; python_version<"3.8"') is
  compared only with declarations that have the very same marker, because 'foo==1' for old
  Pythons and 'foo==2' for new ones is not a conflict. Lockfile entries record what was
  really installed, so they are compared with the declarations without a marker.
- Node: a lockfile entry is compared only with the package.json declaration whose range it
  was recorded for (Evidence.requested), and with other lockfile entries for that same range.
  A yarn/pnpm lockfile can hold 'lodash@^3' and 'lodash@^4' side by side without a conflict.
  Entries that record no range are used only as matching_locks (reconcile.py) uses them: not
  from a file that records ranges for this name, and only when they agree on one version.
  pnpm's 'packages' list never counts: it lists every copy installed for anyone (a peer
  dependency that this project does not install still shows up there).
  An alias ('"vue35": "npm:vue@3.5.42"') is a second copy installed under another name, so it
  is compared only with clues of the same alias.
- Container images: only two different digests conflict. Different tags of one image
  ('node:18' and 'node:18-alpine' in a multi-stage build) are normal.
- Clues without a usable version (git, local path, URL, environment variable, workspace
  link) are left out.
"""

from dataclasses import dataclass

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from analyzer.models import Evidence
from analyzer.parsers.npm_spec import RANGE, classify, exact_version, satisfies

SKIPPED_TAGS = frozenset({"env-var", "local", "url", "catalog", "workspace", "git"})
PNPM_LOCK = "pnpm-lock"  # Evidence.source_type of pnpm-lock.yaml entries


@dataclass
class Conflict:
    """One conflict: a sentence for people, the two clues that clash, and whether a lockfile
    is one of them (observation OBS-03 'manifest and lockfile inconsistent') or not (OBS-10
    'conflicting versions across files')."""

    message: str
    items: list[Evidence]

    @property
    def with_lockfile(self) -> bool:
        """True if one of the clashing clues is a lockfile entry."""
        return any("lock-entry" in item.tags for item in self.items)


@dataclass
class Clue:
    """One version clue: an exact version or a range, where it came from, and the group it
    is compared within (a Python marker, or the npm range a lockfile entry was recorded for)."""

    item: Evidence
    text: str
    exact: bool
    group: str


def find_conflicts(items: list[Evidence], ecosystem: str) -> list[Conflict]:
    """Return one Conflict per clash found among items (empty: none), each with a sentence.

    items are all the clues for one package in one project (one merge-key group). They are
    read in a fixed order (declarations first, then by file and line), so the sentences don't
    depend on the order the clues arrive in.
    """
    items = sorted(items, key=place)
    if ecosystem == "docker":
        return digest_conflicts(items)
    clues = version_clues(items, ecosystem)
    found: list[Conflict] = []
    pins = [clue for clue in clues if clue.exact]
    ranges = [clue for clue in clues if not clue.exact]
    for index, first in enumerate(pins):
        for second in pins[index + 1 :]:
            if comparable(first, second, ecosystem) and not same_version(
                first.text, second.text, ecosystem
            ):
                message = (
                    f"{where(first)} has version {first.text}, but {where(second)} has "
                    f"version {second.text}."
                )
                found.append(Conflict(message, [first.item, second.item]))
    for pin in pins:
        for wanted in ranges:
            if not comparable(pin, wanted, ecosystem):
                continue
            if fits(pin.text, wanted.text, ecosystem) is False:
                message = (
                    f"{where(pin)} has version {pin.text}, which is outside the range "
                    f"'{wanted.text}' from {where(wanted)}."
                )
                found.append(Conflict(message, [pin.item, wanted.item]))
    if ecosystem == "node":
        found += stale_lock_conflicts(items)
    unique: dict[str, Conflict] = {}
    for conflict in found:
        unique.setdefault(conflict.message, conflict)  # no repeats, first-seen order
    return list(unique.values())


def stale_lock_conflicts(items: list[Evidence]) -> list[Conflict]:
    """Node: package.json asks for a range the lockfile never recorded, and the version the
    lockfile installed (for its older range) is outside the new range.

    Example: the lockfile installed dotenv 16.4.7 for '^16.4.5', then package.json was edited
    to '^15.0.0' without reinstalling. The two files now hold incompatible versions, so it is a
    conflict (requirements: 'Conflicting declaration'), not just an out-of-date lockfile.
    A stale entry whose version still fits the new range is not a conflict (OBS-03 still says
    the lockfile is out of date). Peers and clues without a usable version are left out.
    """
    locks = [
        item
        for item in items
        if "lock-entry" in item.tags
        and item.requested
        and item.version_spec
        and not SKIPPED_TAGS & set(item.tags)
    ]
    found: list[Conflict] = []
    for wanted in items:
        if wanted.kind != "declared" or "lock-entry" in wanted.tags or not wanted.requested:
            continue
        if wanted.scope == "peer" or "peer" in wanted.tags or SKIPPED_TAGS & set(wanted.tags):
            continue
        asked = " ".join(wanted.requested.split())
        if (
            exact_version(wanted.version_spec) is None
            and classify(wanted.version_spec).kind != RANGE
        ):
            continue  # not a version or range we can check ('latest', a tag, ...)
        mine = [lock for lock in locks if lock.alias == wanted.alias]
        if any(" ".join(lock.requested.split()) == asked for lock in mine):
            continue  # the lockfile has an entry for this very range: not stale
        for lock in mine:
            if (
                exact_version(lock.version_spec) is not None
                and fits(lock.version_spec, wanted.version_spec, "node") is False
            ):
                message = (
                    f"{where_item(lock)} installed version {lock.version_spec} for "
                    f"'{lock.requested}', which is outside the range '{wanted.requested}' "
                    f"from {where_item(wanted)}; the lockfile is out of date."
                )
                found.append(Conflict(message, [lock, wanted]))
    return found


def version_clues(items: list[Evidence], ecosystem: str) -> list[Clue]:
    """Turn the declarations, constraints and lockfile entries into exact or range clues."""
    clues: list[Clue] = []
    unranged = unranged_locks(items) if ecosystem == "node" else []
    for item in items:
        if item.kind not in ("declared", "resolved") or not item.version_spec:
            continue
        if SKIPPED_TAGS & set(item.tags):
            continue
        is_lock = "lock-entry" in item.tags
        if ecosystem == "node" and is_lock and not item.requested:
            if not any(item is usable for usable in unranged):
                continue
        if ecosystem == "node":
            clue = node_clue(item, is_lock)
        else:
            clue = python_clue(item, is_lock)
        if clue is not None:
            clues.append(clue)
    return clues


def unranged_locks(items: list[Evidence]) -> list[Evidence]:
    """The Node lockfile entries without a recorded range that may take part (see the module
    docstring): not pnpm's 'packages' list, not from a file that records ranges for this name,
    and only when they all agree on one version."""
    locks = [item for item in items if "lock-entry" in item.tags]
    files_with_ranges = {item.file_path for item in locks if item.requested}
    usable = [
        item
        for item in locks
        if not item.requested
        and item.source_type != PNPM_LOCK
        and item.file_path not in files_with_ranges
    ]
    return usable if len({item.version_spec for item in usable}) == 1 else []


def python_clue(item: Evidence, is_lock: bool) -> Clue | None:
    """'==1.2.3' → exact 1.2.3; any other readable specifier set → range; else None."""
    try:
        specifiers = list(SpecifierSet(item.version_spec))
    except InvalidSpecifier:
        return None
    group = "" if is_lock else item.marker
    only = specifiers[0] if len(specifiers) == 1 else None
    if only is not None and only.operator in ("==", "===") and "*" not in only.version:
        return Clue(item, only.version, True, group)
    if is_lock:
        return None
    return Clue(item, item.version_spec, False, group)


def node_clue(item: Evidence, is_lock: bool) -> Clue | None:
    """A lockfile version or an exact package.json version → exact; an npm range → range.

    A lockfile entry's group is the range it was recorded for ('' when the lockfile does not
    say); a package.json clue's group is its own spec as written.
    """
    group = " ".join((item.requested or "").split())
    version = exact_version(item.version_spec)
    if version is not None:
        return Clue(item, version, True, group)
    if is_lock or classify(item.version_spec).kind != RANGE:
        return None
    return Clue(item, item.version_spec, False, group)


def comparable(first: Clue, second: Clue, ecosystem: str) -> bool:
    """Should these two clues be compared at all? (see the module docstring)"""
    if ecosystem != "node":
        return first.group == second.group
    if first.item.alias != second.item.alias:
        return False  # an alias is another installed copy
    first_lock = "lock-entry" in first.item.tags
    second_lock = "lock-entry" in second.item.tags
    if not first_lock and not second_lock:
        return True  # two package.json entries (e.g. dependencies and devDependencies)
    if first.group == "" or second.group == "":
        return True  # a lockfile that records no range applies to every declaration
    return first.group == second.group


def same_version(first: str, second: str, ecosystem: str) -> bool:
    """True if both texts name one version ('1.0' and '1.0.0' are the same in Python)."""
    if ecosystem == "node":
        return first.removeprefix("v") == second.removeprefix("v")
    try:
        return Version(first) == Version(second)
    except InvalidVersion:
        return first == second


def fits(version: str, spec: str, ecosystem: str) -> bool | None:
    """Does version fit the range spec? None when either cannot be read (no conflict then)."""
    if ecosystem == "node":
        return satisfies(version, spec)
    try:
        parsed = Version(version)  # packaging calls an unreadable version 'not inside'
        return SpecifierSet(spec).contains(parsed, prereleases=True)
    except (InvalidSpecifier, InvalidVersion):
        return None


def digest_conflicts(items: list[Evidence]) -> list[Conflict]:
    """Container images conflict only when two different digests are named."""
    digests = [item for item in items if "image-digest" in item.tags and item.ref]
    if len({item.ref for item in digests}) < 2:
        return []
    first = digests[0]
    return [
        Conflict(
            f"{where_item(first)} pins digest {first.ref}, but {where_item(other)} pins digest "
            f"{other.ref}.",
            [first, other],
        )
        for other in digests[1:]
        if other.ref != first.ref
    ]


def place(item: Evidence) -> tuple[bool, str, int]:
    """Sort key: declarations before lockfile entries, then file path, then line."""
    return "lock-entry" in item.tags, item.file_path, item.line


def where(clue: Clue) -> str:
    """'requirements.txt line 3' for a clue."""
    return where_item(clue.item)


def where_item(item: Evidence) -> str:
    """'requirements.txt line 3' for an evidence item."""
    return f"{item.file_path} line {item.line}"
