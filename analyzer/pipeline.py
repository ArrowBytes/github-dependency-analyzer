"""The engine: analyze(url) runs every step and returns an AnalysisResult. No Flask in here."""

from analyzer.config import AnalysisConfig
from analyzer.discovery import discover, workspace_files
from analyzer.github_client import GitHubClient, Tree
from analyzer.graphs import build_graphs
from analyzer.manifests import parse_dependency_files
from analyzer.mapping import map_imports
from analyzer.models import (
    AnalysisResult,
    Dependency,
    Discovery,
    Evidence,
    Issue,
    Project,
    Snapshot,
    utc_now_iso,
)
from analyzer.observations import build_observations
from analyzer.reconcile import reconcile, transitive_counts, uncertain_mappings
from analyzer.sources import ScannedSources, scan_sources
from analyzer.summary import build_summary
from analyzer.url_parser import RepoRef, parse_github_url

INFRASTRUCTURE_ID = "infrastructure:."
NO_TOKEN_LIMITATION = (
    "No GitHub token was found in .env, so GitHub allows only 60 API calls per hour."
)
TRUNCATED_LIMITATION = (
    "GitHub's file list for this repository was truncated (too many files), so some files "
    "were not examined."
)


def analyze(
    url: str, config: AnalysisConfig | None = None, client: GitHubClient | None = None
) -> AnalysisResult:
    """Analyze the public GitHub repository at url and return everything found."""
    repo_ref = parse_github_url(url)
    if config is None:
        config = AnalysisConfig()
    if client is None:
        client = GitHubClient.from_env()
    client.check_rate_limit()
    snapshot = take_snapshot(client, repo_ref)
    tree = client.get_tree(snapshot.owner, snapshot.repo, snapshot.sha)
    owner, repo, sha = snapshot.owner, snapshot.repo, snapshot.sha
    max_bytes = config.max_manifest_bytes
    config_entries = workspace_files(tree, config)
    config_files = client.download_files(owner, repo, sha, config_entries, max_bytes)
    projects, discovery, discovery_issues = discover(tree, config, config_files.texts)
    projects = with_infrastructure_group(projects, discovery)
    parsed = parse_dependency_files(
        projects,
        tree,
        lambda entries: client.download_files(owner, repo, sha, entries, max_bytes),
        prefetched={entry.path: config_files.texts.get(entry.path) for entry in config_entries},
    )
    sources = scan_sources(
        projects,
        tree,
        lambda entries: client.download_files(owner, repo, sha, entries, config.max_file_bytes),
    )
    mapped = map_imports(
        wanted_evidence(parsed.evidence + sources.evidence, config), projects, tree
    )
    evidence = mapped.evidence
    add_line_links(snapshot, evidence)
    discovery.not_analyzed = sorted(
        discovery.not_analyzed + parsed.not_analyzed, key=lambda item: item.path
    )
    count_transitive(projects, evidence)
    missed = sorted(config_files.missed + parsed.missed + sources.missed)
    limitations = import_limitations(
        config, sources, uncertain_mappings(evidence), mapped.local_imports
    )
    limitations += collect_limitations(client, tree, discovery, missed, parsed.os_package_lines)
    dependencies, hidden = visible_dependencies(
        reconcile(evidence, sources.scanned_projects), config
    )
    limitations += hidden_limitation(config, hidden)
    observations = build_observations(projects, dependencies, evidence, snapshot.file_url)
    issues = (
        tree_issues(tree) + config_files.issues + discovery_issues + parsed.issues + sources.issues
    )
    summary = build_summary(
        projects,
        discovery,
        dependencies,
        observations,
        issues,
        config,
        client.usage(),
        missed,
        tree.truncated,
    )
    return AnalysisResult(
        snapshot=snapshot,
        config=config,
        summary=summary,
        projects=projects,
        discovery=discovery,
        dependencies=dependencies,
        observations=observations,
        graphs=build_graphs(f"{owner}/{repo}", projects, dependencies),
        limitations=limitations,
        issues=issues,
    )


def take_snapshot(client: GitHubClient, repo_ref: RepoRef) -> Snapshot:
    """Check the repo, then pin the exact commit that every later step uses."""
    info = client.get_repo(repo_ref.owner, repo_ref.repo)
    branch = repo_ref.ref or info.default_branch
    commit = client.get_commit(info.owner, info.repo, branch)
    return Snapshot(
        owner=info.owner,
        repo=info.repo,
        branch=branch,
        sha=commit.sha,
        commit_date=commit.date,
        commit_message=commit.message,
        analyzed_at=utc_now_iso(),
    )


def with_infrastructure_group(projects: list[Project], discovery: Discovery) -> list[Project]:
    """Add the repo-level 'infrastructure:.' group for Docker files outside every project folder.

    It is not a real project (no manifest), so discovery's project count is not changed.
    """
    if not discovery.repo_docker_files:
        return projects
    group = Project(
        id=INFRASTRUCTURE_ID,
        path=".",
        ecosystem="docker",
        has_manifest=False,
        docker_files=list(discovery.repo_docker_files),
    )
    return sorted([*projects, group], key=lambda project: (project.path, project.ecosystem))


def wanted_evidence(evidence: list[Evidence], config: AnalysisConfig) -> list[Evidence]:
    """With 'ecosystem: python' (or node), drop packages a Dockerfile installs for the other one.

    Images are always kept.
    """
    if config.ecosystem == "auto":
        return evidence
    return [item for item in evidence if item.ecosystem in ("", "docker", config.ecosystem)]


def add_line_links(snapshot: Snapshot, evidence: list[Evidence]) -> None:
    """Give each evidence item its permanent GitHub link to the exact line at the snapshot.

    GitHub shows notebooks rendered, without line numbers, so a notebook clue links the file.
    """
    for item in evidence:
        if item.cell is None:
            item.file_url = snapshot.line_url(item.file_path, item.line)
        else:
            item.file_url = snapshot.file_url(item.file_path)


def count_transitive(projects: list[Project], evidence: list[Evidence]) -> None:
    """Record per project how many lockfile/constraint names it does not declare directly."""
    counts = transitive_counts(evidence)
    for project in projects:
        project.transitive_ignored_count = counts.get(project.id, 0)


def collect_limitations(
    client: GitHubClient,
    tree: Tree,
    discovery: Discovery,
    missed: list[str],
    os_package_lines: int = 0,
) -> list[str]:
    """Everything the reader should know that limits how complete this result is."""
    limitations: list[str] = []
    if not client.has_token:
        limitations.append(NO_TOKEN_LIMITATION)
    if tree.truncated:
        limitations.append(TRUNCATED_LIMITATION)
    if discovery.source_files_selected < discovery.source_files_total:
        limitations.append(
            f"Source-file limit: {discovery.source_files_selected} of "
            f"{discovery.source_files_total} source files are selected for scanning."
        )
    if discovery.not_analyzed:
        limitations.append(
            f"{len(discovery.not_analyzed)} file(s) were found but not analyzed because their "
            "format is not supported yet (see 'Found but not analyzed')."
        )
    if os_package_lines:
        limitations.append(
            f"{os_package_lines} Dockerfile RUN line(s) install operating-system packages "
            "(apt-get, apk, ...); those are out of scope and not listed."
        )
    if missed:
        limitations.append(
            f"INCOMPLETE: {len(missed)} file(s) could not be downloaded: {', '.join(missed)}."
        )
    return limitations


def import_limitations(
    config: AnalysisConfig, sources: ScannedSources, uncertain: int, local_imports: int = 0
) -> list[str]:
    """What limits the import scan: turned off, guessed package names, the projects' own
    modules set aside, dynamic imports with computed names."""
    if not config.analyze_imports:
        return [
            "Import analysis is turned off (analyze_imports: false), so no dependency can be "
            "confirmed as used."
        ]
    limitations: list[str] = []
    if sources.scanned_projects:
        limitations.append(
            "Imports are matched to packages by name, by swapping '_' and '-', and through "
            "data/import_map.yaml (e.g. 'yaml' → pyyaml); "
            f"{uncertain} imported name(s) that no project declares are not in that list, so "
            "their package name is assumed to be the import name (mapping uncertain). "
            f"{local_imports} import(s) of the projects' own modules were set aside, as were "
            "imports of the repository's other packages, Python's standard library and Node's "
            "own modules."
        )
    if sources.unknown_dynamic:
        limitations.append(
            f"{sources.unknown_dynamic} dynamic import(s) use a computed module name, which "
            "can't be known without running the code."
        )
    return limitations


def visible_dependencies(
    dependencies: list[Dependency], config: AnalysisConfig
) -> tuple[list[Dependency], int]:
    """Apply 'include_dev: false' (hide dependencies whose scopes are all dev or test) and
    'include_tests: false' (hide those whose scopes are all test). Returns (kept, hidden count).
    """
    hidden_scopes: set[str] = set()
    if not config.include_dev:
        hidden_scopes |= {"dev", "test"}
    if not config.include_tests:
        hidden_scopes.add("test")
    kept = [d for d in dependencies if not (d.scopes and set(d.scopes) <= hidden_scopes)]
    return kept, len(dependencies) - len(kept)


def hidden_limitation(config: AnalysisConfig, hidden: int) -> list[str]:
    """Say how many dependencies the dev/test options hid."""
    if not hidden:
        return []
    options = [
        f"{name}: false"
        for name, value in (
            ("include_dev", config.include_dev),
            ("include_tests", config.include_tests),
        )
        if not value
    ]
    return [
        f"{hidden} dependency row(s) used only for development or tests are hidden "
        f"({', '.join(options)})."
    ]


def tree_issues(tree: Tree) -> list[Issue]:
    """Issues found from the file list alone (a truncated list)."""
    issues: list[Issue] = []
    if tree.truncated:
        issues.append(
            Issue(
                code="TREE_TRUNCATED",
                severity="warning",
                file="",
                message="GitHub returned only part of the file list.",
                hint="Use the 'subfolder' option to analyze a smaller part of the repository.",
            )
        )
    return issues
