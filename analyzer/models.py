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

    def line_url(self, path: str, line: int) -> str:
        """Permanent GitHub link to one line of one file at this commit."""
        return f"https://github.com/{self.owner}/{self.repo}/blob/{self.sha}/{quote(path)}#L{line}"


@dataclass
class Project:
    """One Python or Node.js project inside the repository."""

    id: str
    path: str
    ecosystem: str
    manifests: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    """One clue: 'file X, line N, says package Y, version Z'. Parsers only ever produce these."""

    kind: str
    raw_name: str
    version_spec: str
    file_path: str
    line: int
    line_text: str
    project_id: str
    scope: str
    file_url: str = ""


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
    """One package for one project, with every piece of evidence about it and our decisions."""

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


@dataclass
class ApiUsage:
    """How much of GitHub's hourly API allowance this run used and what is left."""

    has_token: bool
    calls_used: int
    remaining: int | None
    limit: int | None
    resets_at: str | None


@dataclass
class AnalysisResult:
    """Everything one run found. This is what becomes analysis.json."""

    snapshot: Snapshot
    config: AnalysisConfig
    incomplete: bool
    missed_files: list[str]
    api_usage: ApiUsage
    projects: list[Project]
    dependencies: list[Dependency]
    limitations: list[str]
    issues: list[Issue]
