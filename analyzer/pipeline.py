"""The engine: analyze(url) runs every step and returns an AnalysisResult. No Flask in here."""

from analyzer.errors import AnalyzerError
from analyzer.github_client import GitHubClient, Tree
from analyzer.models import AnalysisResult, Evidence, Issue, Project, Snapshot, utc_now_iso
from analyzer.parsers import python_requirements
from analyzer.reconcile import reconcile
from analyzer.url_parser import RepoRef, parse_github_url

ROOT_REQUIREMENTS = "requirements.txt"
M1_LIMITATIONS = [
    "Only the root requirements.txt is read; other dependency files and sub-folders are not "
    "analyzed yet.",
    "Source-code imports are not analyzed yet, so no dependency can be confirmed as used.",
]


def analyze(url: str, client: GitHubClient | None = None) -> AnalysisResult:
    """Analyze the public GitHub repository at url and return everything found."""
    repo_ref = parse_github_url(url)
    if client is None:
        client = GitHubClient.from_env()
    snapshot = take_snapshot(client, repo_ref)
    tree = client.get_tree(snapshot.owner, snapshot.repo, snapshot.sha)
    projects, evidence, issues = read_root_requirements(client, snapshot, tree)
    return AnalysisResult(
        snapshot=snapshot,
        projects=projects,
        dependencies=reconcile(evidence),
        limitations=list(M1_LIMITATIONS),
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


def read_root_requirements(
    client: GitHubClient, snapshot: Snapshot, tree: Tree
) -> tuple[list[Project], list[Evidence], list[Issue]]:
    """Download and parse the root requirements.txt if the file list contains one."""
    file_paths = {entry.path for entry in tree.entries if entry.type == "blob"}
    if ROOT_REQUIREMENTS not in file_paths:
        return [], [], [no_requirements_issue()]
    project = Project(id="python:.", path=".", ecosystem="python", manifests=[ROOT_REQUIREMENTS])
    try:
        text = client.get_file_text(snapshot.owner, snapshot.repo, snapshot.sha, ROOT_REQUIREMENTS)
    except (AnalyzerError, UnicodeDecodeError) as error:
        return [project], [], [unreadable_file_issue(ROOT_REQUIREMENTS, error)]
    evidence, issues = python_requirements.parse(ROOT_REQUIREMENTS, text, project)
    for item in evidence:
        item.file_url = snapshot.line_url(item.file_path, item.line)
    return [project], evidence, issues


def no_requirements_issue() -> Issue:
    """Issue explaining that there is no root requirements.txt to read."""
    return Issue(
        code="NO_ROOT_REQUIREMENTS",
        severity="info",
        file="",
        message="No requirements.txt was found at the repository root.",
        hint="This version reads only the root requirements.txt; more file types are coming.",
    )


def unreadable_file_issue(path: str, error: Exception) -> Issue:
    """Issue for a file that could not be downloaded or is not UTF-8 text."""
    reason = "it is not UTF-8 text" if isinstance(error, UnicodeDecodeError) else str(error)
    return Issue(
        code="FILE_UNREADABLE",
        severity="warning",
        file=path,
        message=f"Could not read {path}: {reason}",
        hint="The file was skipped. Try again later if this was a network problem.",
    )
