"""Data shapes shared by the whole engine (minimal M1 version; later milestones add fields)."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import quote

from analyzer.config import AnalysisConfig


def utc_now_iso() -> str:
    """Return the current UTC time as ISO 8601 text, e.g. '2026-11-30T15:02:11Z'."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_to_iso(epoch_seconds: int) -> str:
    """Turn a Unix time (seconds since 1970, as GitHub sends) into ISO text in UTC."""
    return datetime.fromtimestamp(epoch_seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_utc(iso_text: str) -> str:
    """Turn ISO text like '2026-11-28T10:14:00Z' into '2026-11-28 10:14 UTC' for people to read."""
    moment = datetime.fromisoformat(iso_text).astimezone(UTC)
    return moment.strftime("%Y-%m-%d %H:%M UTC")


@dataclass
class Snapshot:
    """The exact repository version analyzed. Every download and every link uses `sha`."""

    owner: str
    repo: str
    branch: str
    sha: str
    commit_date: str
    commit_message: str
    analyzed_at: str

    @property
    def short_sha(self) -> str:
        """The first 7 characters of the commit SHA, as GitHub shows it."""
        return self.sha[:7]

    def stamp(self) -> str:
        """The one-line header shown at the top of every result and report."""
        return (
            f"Analysis of {self.owner}/{self.repo} @ {self.branch}, commit {self.short_sha} "
            f"(committed {format_utc(self.commit_date)}), analyzed {format_utc(self.analyzed_at)}"
        )

    def file_url(self, path: str) -> str:
        """Permanent GitHub link to one file at this commit."""
        return f"https://github.com/{self.owner}/{self.repo}/blob/{self.sha}/{quote(path)}"

    def line_url(self, path: str, line: int) -> str:
        """Permanent GitHub link to one line of one file at this commit."""
        return f"{self.file_url(path)}#L{line}"


@dataclass
class FileLink:
    """One file pointing at another, e.g. a Dockerfile line 'pip install -r requirements.txt'.

    target is the path as written in the file (inside a container it may not match the repo).
    how says what made the link: "pip -r", "pip -c" or "compose build".
    """

    file: str
    line: int
    target: str
    how: str


@dataclass
class Project:
    """One Python or Node.js project inside the repository (a folder + an ecosystem).

    has_manifest is False for the "(no manifest)" project that collects loose source files.
    source_files are the files chosen for import scanning (test_files is the subset that are
    tests); source_files_total counts every candidate, so the page can say "Scanned N of M".
    workspace_root is the folder of the Node workspace this project is a member of, if any.
    info holds facts about a project that are not dependencies: its package "name" (Python:
    pyproject.toml, setup.cfg or setup.py; Node: package.json), and for Node
    "engines.<tool>" (e.g. engines.node = ">=18") and "packageManager" (e.g. "pnpm@9.1.0").
    file_links lists Docker files pointing at other files (requirements files, Dockerfiles).
    The repo-level "infrastructure:." group (ecosystem "docker") holds Docker files that sit
    outside every project folder.
    transitive_ignored_count counts lockfile/constraint names the project does not declare
    directly (dependencies of dependencies, out of scope).
    overrides (Node) lists the packages package.json forces to a version (yarn "resolutions",
    npm "overrides", "pnpm.overrides"); the lockfile then records the forced version.
    """

    id: str
    path: str
    ecosystem: str
    has_manifest: bool = True
    manifests: list[str] = field(default_factory=list)
    lockfiles: list[str] = field(default_factory=list)
    docker_files: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    source_files_total: int = 0
    workspace_root: str | None = None
    info: dict[str, str] = field(default_factory=dict)
    file_links: list[FileLink] = field(default_factory=list)
    transitive_ignored_count: int = 0
    overrides: list[str] = field(default_factory=list)


@dataclass
class LogEntry:
    """One line of the discovery log: what happened to a file (or a whole folder) and why.

    action is "used" or "skipped". files is how many files the line covers (more than 1 for a
    whole ignored folder).
    """

    path: str
    action: str
    reason: str
    files: int = 1


@dataclass
class NotAnalyzed:
    """A file we recognise but cannot read yet (e.g. bun.lock). Listed, never silently ignored."""

    path: str
    reason: str


@dataclass
class Discovery:
    """What discovery found apart from the projects themselves: monorepo answer, counts, log."""

    monorepo: bool
    monorepo_reason: str
    repo_docker_files: list[str]
    not_analyzed: list[NotAnalyzed]
    source_files_total: int
    source_files_selected: int
    files_total: int
    files_used: int
    files_skipped: int
    files_other: int
    log: list[LogEntry]


@dataclass
class Evidence:
    """One clue: 'file X, line N, says package Y, version Z'. Parsers only ever produce these.

    kind: "declared" (manifest or Dockerfile RUN install), "resolved" (lockfile), "referenced"
          (a package's command used in package.json "scripts"), "infrastructure" (a container
          image from a Dockerfile or Compose file) or "observed" (an import in source code).
    ecosystem: "python", "node" or "docker"; empty means the project's own ecosystem.
    source_type: the kind of file, e.g. "requirements", "package-json", "npm-lock", "dockerfile".
    tags: short labels, e.g. "lock-entry", "constraint", "editable", "local", "git",
          "git-commit", "git-branch", "url", "env-var", "workspace", "alias", "bundled",
          "group" (a PEP 735 dependency group or a Poetry group);
          images: "image-digest", "image-tag", "image-latest", "image-untagged", "service",
          "copy-from"; imports: "optional", "type-only", "dynamic", "regex-fallback", "test",
          "builtin" (a Node module), "stdlib" (Python standard library), "workspace"
          (another package of this repository).
    extras / marker: PEP 508 extras ("security") and environment marker ('python_version<"3.12"').
    location / ref: the git URL or local path (no passwords) and the git branch or commit; for a
          script reference, location is the script's name; for an image, location is the
          reference as written after variables are filled in, and ref is its digest; for an
          import, location is the full module ('google.cloud.storage', raw_name 'google').
    alias: the name a Node package is installed under when it is an alias
          ('"my-react": "npm:react@18"' → raw_name "react", alias "my-react").
    requested: the exact version text a Node project asked for: in package.json the spec as
          written, in a lockfile the range the lockfile recorded. The reconciler uses the
          lockfile entry whose range matches package.json (yarn/pnpm can hold several versions).
    cell: for an import in a Jupyter notebook, the cell number (1-based); line is then the line
          inside that cell.
    package / mapping: for an import, the normalized package it was matched to and how
          ("exact", "swap", "import map", "namespace" or "unmapped"; spec 5.9).
    """

    kind: str
    raw_name: str
    version_spec: str
    file_path: str
    line: int
    line_text: str
    project_id: str
    scope: str
    file_url: str = ""
    source_type: str = ""
    tags: list[str] = field(default_factory=list)
    extras: list[str] = field(default_factory=list)
    marker: str = ""
    location: str = ""
    ref: str = ""
    alias: str = ""
    requested: str = ""
    ecosystem: str = ""
    cell: int | None = None
    package: str = ""
    mapping: str = ""


@dataclass
class Issue:
    """A non-fatal problem (e.g. a malformed line). The run carries on and reports it."""

    code: str
    severity: str
    file: str
    message: str
    hint: str


@dataclass
class Dependency:
    """One package for one project, with every piece of evidence about it and our decisions.

    conflicts: one sentence per version conflict found (empty: none).
    confidence / confidence_score / confidence_points / confidence_breakdown: the level
          (High, Medium, Low), the score 0-100, the points it is made of, and the sentence
          that explains it (spec 5.10).
    category / purpose: what kind of thing it is ("framework", "tool", ...) and that combined
          with its main scope ("runtime framework").
    """

    name: str
    ecosystem: str
    project_id: str
    scopes: list[str]
    status: str
    observed: bool
    version_certainty: str
    version_source: str
    resolved_version: str | None
    declared_specs: list[str]
    evidence: list[Evidence]
    notes: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    confidence: str = ""
    confidence_score: int = 0
    confidence_points: dict[str, int] = field(default_factory=dict)
    confidence_breakdown: str = ""
    category: str = ""
    purpose: str = ""


@dataclass
class ObservationLink:
    """Where an observation's evidence is: a file, its line (None for a whole file) and the
    permanent GitHub link."""

    file: str
    line: int | None
    url: str


@dataclass
class Observation:
    """A "worth a look" note about how dependencies are managed (spec 5.11), e.g. OBS-02 "no
    lockfile". These are dependency-management observations, not vulnerability findings.

    severity: "warning" or "info". dependency: the package it is about, or None for a note
    about the whole project.
    """

    code: str
    severity: str
    project_id: str
    dependency: str | None
    message: str
    evidence: list[ObservationLink] = field(default_factory=list)


@dataclass
class ApiUsage:
    """How much of GitHub's hourly API allowance this run used and what is left."""

    has_token: bool
    calls_used: int
    remaining: int | None
    limit: int | None
    resets_at: str | None


@dataclass
class OverallConfidence:
    """How far the whole result can be trusted (spec 5.12): High, Medium or Low, and why."""

    level: str
    reasons: list[str]


@dataclass
class Summary:
    """The headline numbers of one run (spec 5.12 'summary').

    project_types: the ecosystems found ("docker", "node", "python"); project_count counts
    real projects (not the repo-level infrastructure group). files_*: from discovery
    (examined = files used for the analysis; skipped = files in ignored folders such as
    node_modules or outside the subfolder; other = files of no interest). by_status /
    by_confidence count the dependency rows shown; observations counts them by severity.
    incomplete is True when a file could not be downloaded (missed_files lists them).
    """

    project_types: list[str]
    project_count: int
    monorepo: bool
    monorepo_reason: str
    files_total: int
    files_examined: int
    files_skipped: int
    files_other: int
    source_files_total: int
    source_files_scanned: int
    dependency_count: int
    by_status: dict[str, int]
    by_confidence: dict[str, int]
    observations: dict[str, int]
    overall_confidence: OverallConfidence
    api_usage: ApiUsage
    incomplete: bool
    missed_files: list[str]


@dataclass
class GraphNode:
    """One node of a graph.

    kind: "repository", "project", "dependency" or "file". projects: the project ids the node
    belongs to (for the per-project filter; empty for the repository). status / confidence:
    for a dependency node. title: the text shown on hover.
    """

    id: str
    label: str
    kind: str
    projects: list[str] = field(default_factory=list)
    status: str = ""
    confidence: str = ""
    title: str = ""


@dataclass
class GraphEdge:
    """One edge: source → target, with a label ("declares", "imports", ...) and its project."""

    source: str
    target: str
    label: str
    project_id: str = ""
    title: str = ""


@dataclass
class Graph:
    """Nodes and edges, both sorted, so the same input always gives the same graph."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]


@dataclass
class Graphs:
    """The two graphs of spec 5.12.

    project: repository → project → direct dependency (dependency nodes coloured by status).
    evidence: file → declares / resolves / imports / references → dependency.
    """

    project: Graph
    evidence: Graph


@dataclass
class AnalysisResult:
    """Everything one run found. This is what becomes analysis.json."""

    snapshot: Snapshot
    config: AnalysisConfig
    summary: Summary
    projects: list[Project]
    discovery: Discovery
    dependencies: list[Dependency]
    observations: list[Observation]
    graphs: Graphs
    limitations: list[str]
    issues: list[Issue]

    @property
    def incomplete(self) -> bool:
        """True when a file could not be downloaded (the result is partial)."""
        return self.summary.incomplete

    @property
    def missed_files(self) -> list[str]:
        """The files that could not be downloaded."""
        return self.summary.missed_files

    @property
    def api_usage(self) -> ApiUsage:
        """GitHub API calls used and left."""
        return self.summary.api_usage
