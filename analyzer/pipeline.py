"""The engine: analyze(url) runs every step and returns an AnalysisResult. No Flask in here."""

from analyzer.config import AnalysisConfig
from analyzer.github_client import GitHubClient, Tree, TreeEntry
from analyzer.models import AnalysisResult, Evidence, Issue, Project, Snapshot, utc_now_iso
from analyzer.parsers import python_requirements
from analyzer.reconcile import reconcile
from analyzer.url_parser import RepoRef, parse_github_url

ROOT_REQUIREMENTS = "requirements.txt"
SCOPE_LIMITATIONS = [
    "Only the root requirements.txt is read; other dependency files and sub-folders are not "
    "analyzed yet.",
    "Source-code imports are not analyzed yet, so no dependency can be confirmed as used.",
]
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
    projects = root_projects(tree)
    downloads = client.download_files(
        snapshot.owner,
        snapshot.repo,
        snapshot.sha,
        files_to_download(tree, projects),
        config.max_manifest_bytes,
    )
    evidence, parse_issues = parse_manifests(snapshot, projects, downloads.texts)
    return AnalysisResult(
        snapshot=snapshot,
        config=config,
        incomplete=bool(downloads.missed),
        missed_files=downloads.missed,
        api_usage=client.usage(),
        projects=projects,
        dependencies=reconcile(evidence),
        limitations=collect_limitations(client, tree, downloads.missed),
        issues=tree_issues(tree, projects) + downloads.issues + parse_issues,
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


def root_projects(tree: Tree) -> list[Project]:
    """Stand-in for discovery (M3): one Python project if requirements.txt is at the root."""
    file_paths = {entry.path for entry in tree.entries if entry.type == "blob"}
    if ROOT_REQUIREMENTS not in file_paths:
        return []
    return [Project(id="python:.", path=".", ecosystem="python", manifests=[ROOT_REQUIREMENTS])]


def files_to_download(tree: Tree, projects: list[Project]) -> list[TreeEntry]:
    """The tree entries of every manifest the projects need (sizes come from the tree)."""
    wanted = {path for project in projects for path in project.manifests}
    return [entry for entry in tree.entries if entry.path in wanted]


def parse_manifests(
    snapshot: Snapshot, projects: list[Project], texts: dict[str, str]
) -> tuple[list[Evidence], list[Issue]]:
    """Parse every downloaded manifest and give each evidence item its GitHub line link."""
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    for project in projects:
        for path in project.manifests:
            if path not in texts:
                continue  # skipped or failed download: already reported as an issue
            found, problems = python_requirements.parse(path, texts[path], project)
            evidence.extend(found)
            issues.extend(problems)
    for item in evidence:
        item.file_url = snapshot.line_url(item.file_path, item.line)
    return evidence, issues


def collect_limitations(client: GitHubClient, tree: Tree, missed: list[str]) -> list[str]:
    """Everything the reader should know that limits how complete this result is."""
    limitations = list(SCOPE_LIMITATIONS)
    if not client.has_token:
        limitations.append(NO_TOKEN_LIMITATION)
    if tree.truncated:
        limitations.append(TRUNCATED_LIMITATION)
    if missed:
        limitations.append(
            f"INCOMPLETE: {len(missed)} file(s) could not be downloaded: {', '.join(missed)}."
        )
    return limitations


def tree_issues(tree: Tree, projects: list[Project]) -> list[Issue]:
    """Issues found from the file list alone (truncated list, nothing to analyze)."""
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
    if not projects:
        issues.append(
            Issue(
                code="NO_ROOT_REQUIREMENTS",
                severity="info",
                file="",
                message="No requirements.txt was found at the repository root.",
                hint="This version reads only the root requirements.txt; more files are coming.",
            )
        )
    return issues
