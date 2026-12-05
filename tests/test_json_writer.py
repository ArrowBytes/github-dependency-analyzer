"""Tests for turning a result into analysis.json."""

import json
from pathlib import Path

from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.models import AnalysisResult
from analyzer.output.json_writer import SCHEMA_VERSION, result_to_dict, write_json
from analyzer.pipeline import analyze


def sample_result() -> AnalysisResult:
    """Analyze the python_basic fixture repo offline."""
    return analyze(
        "https://github.com/octo/demo", client=FakeGitHubClient(FIXTURE_REPOS / "python_basic")
    )


def test_dict_has_all_sections_in_order() -> None:
    """The JSON has a schema version, the snapshot (with stamp) and every result section."""
    data = result_to_dict(sample_result())
    assert list(data) == [
        "schema_version",
        "snapshot",
        "config",
        "summary",
        "projects",
        "discovery",
        "dependencies",
        "observations",
        "graphs",
        "limitations",
        "issues",
    ]
    assert list(data["discovery"]) == ["repo_docker_files", "not_analyzed", "log"]
    assert list(data["graphs"]) == ["project", "evidence"]
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["snapshot"]["stamp"].startswith("Analysis of octo/demo @ main")
    assert data["dependencies"][0]["evidence"][0]["line"] == 2
    assert data["config"]["max_source_files"] == 500
    assert data["summary"]["api_usage"]["calls_used"] == 3


def test_write_json_creates_readable_file(tmp_path: Path) -> None:
    """write_json saves analysis.json in the given folder and it loads back as the same data."""
    result = sample_result()
    path = write_json(result, tmp_path)
    assert path.name == "analysis.json"
    assert path.parent == tmp_path
    assert json.loads(path.read_text(encoding="utf-8")) == result_to_dict(result)
