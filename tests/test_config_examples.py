"""The example config files in config/ (spec 5.15): each one loads and does what its name says."""

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.config import DEFAULT_IGNORED_DIRS, PROJECT_ROOT, AnalysisConfig, build_config
from analyzer.models import AnalysisResult
from analyzer.pipeline import analyze

CONFIG_FOLDER = PROJECT_ROOT / "config"
URL = "https://github.com/octo/demo"
# Each example file and the settings it changes (all others keep their defaults).
CHANGES = {
    "python-only": {"ecosystem"},
    "node-only": {"ecosystem"},
    "no-dev": {"include_dev", "include_tests"},
    "no-imports": {"analyze_imports"},
    "strict-limits": {
        "max_source_files",
        "max_file_size_mb",
        "max_manifest_size_mb",
        "ignored_dirs",
    },
}
EXAMPLES = list(CHANGES)


def example(name: str) -> AnalysisConfig:
    """Load config/<name>.yaml the way the app does (defaults < file)."""
    return build_config(CONFIG_FOLDER / f"{name}.yaml")


def run_with(name: str) -> AnalysisResult:
    """The mixed_monorepo fixture (Python, Node and Docker) analyzed with one example file."""
    return analyze(URL, example(name), FakeGitHubClient(FIXTURE_REPOS / "mixed_monorepo"))


def run_with_defaults() -> AnalysisResult:
    """The mixed_monorepo fixture with the built-in defaults."""
    return analyze(URL, AnalysisConfig(), FakeGitHubClient(FIXTURE_REPOS / "mixed_monorepo"))


def test_every_example_file_is_tested() -> None:
    """A new example file needs a test here too."""
    names = sorted(path.stem for path in CONFIG_FOLDER.glob("*.yaml"))
    assert names == sorted(["default", *EXAMPLES])


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_changes_only_what_it_says(name: str) -> None:
    """Each example changes a few settings; the rest stay at the defaults."""
    changed = {
        key for key, value in vars(example(name)).items() if value != getattr(AnalysisConfig(), key)
    }
    assert changed == CHANGES[name]


@pytest.mark.parametrize(("name", "kept"), [("python-only", "python"), ("node-only", "node")])
def test_one_ecosystem_examples(name: str, kept: str) -> None:
    """python-only / node-only keep only that ecosystem's projects (Docker files are not
    Python or Node, so the repo-level Docker group may stay)."""
    result = run_with(name)
    ecosystems = {project.ecosystem for project in result.projects} - {"docker"}
    assert ecosystems == {kept}


def test_no_dev_example_hides_dev_rows() -> None:
    """no-dev: no row is needed only for development or testing."""
    everything = run_with_defaults()
    result = run_with("no-dev")
    assert len(result.dependencies) < len(everything.dependencies)
    for dependency in result.dependencies:
        assert set(dependency.scopes) - {"dev", "test"}


def test_no_imports_example_observes_nothing() -> None:
    """no-imports: nothing is observed and the overall confidence is Low."""
    result = run_with("no-imports")
    assert not any(dependency.observed for dependency in result.dependencies)
    assert result.summary.overall_confidence.level == "Low"


def test_strict_limits_keeps_the_default_ignored_folders() -> None:
    """strict-limits only adds folders to the default list, it never drops one."""
    ignored = example("strict-limits").ignored_dirs
    assert ignored[: len(DEFAULT_IGNORED_DIRS)] == DEFAULT_IGNORED_DIRS
    assert ignored[len(DEFAULT_IGNORED_DIRS) :] == ["docs", "examples"]
