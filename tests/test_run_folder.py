"""Tests for saving a run into its folder (spec 5.12) and the 'output' setting."""

import json
import re
from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.config import AnalysisConfig
from analyzer.models import AnalysisResult
from analyzer.output.run_folder import new_run_folder, run_folder_name, save_run
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"


def result_with(output: str) -> AnalysisResult:
    """python_basic analyzed offline with the given output setting."""
    config = AnalysisConfig(output=output)
    return analyze(URL, config, FakeGitHubClient(FIXTURE_REPOS / "python_basic"))


def test_run_folder_name_format() -> None:
    """Folder names look like octo_demo_abc1234_2026-12-04_1502."""
    name = run_folder_name(result_with("both").snapshot)
    assert re.fullmatch(r"octo_demo_abc1234_\d{4}-\d{2}-\d{2}_\d{4}", name)


def test_same_name_gets_a_number(tmp_path: Path) -> None:
    """A second run in the same minute never overwrites the first."""
    names = [new_run_folder(tmp_path / "output", "run").name for _ in range(3)]
    assert names == ["run", "run_2", "run_3"]


@pytest.mark.parametrize(
    ("output", "json_file", "report"),
    [("both", True, True), ("json", True, False), ("report", False, True)],
)
def test_output_setting_decides_the_files(
    tmp_path: Path, output: str, json_file: bool, report: bool
) -> None:
    """both: JSON + report + images; json: JSON only; report: report + images."""
    saved = save_run(result_with(output), tmp_path)
    assert saved.folder == tmp_path / saved.run_id
    assert ("analysis.json" in saved.files) is json_file
    assert ("report.html" in saved.files) is report
    assert ("graphs/overview.svg" in saved.files) is report
    on_disk = sorted(
        str(path.relative_to(saved.folder)) for path in saved.folder.rglob("*") if path.is_file()
    )
    assert on_disk == sorted(saved.files)


def test_saved_json_is_the_result(tmp_path: Path) -> None:
    """analysis.json in the run folder holds the schema 1.0 result."""
    saved = save_run(result_with("json"), tmp_path)
    data = json.loads((saved.folder / "analysis.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0"
    assert "run" not in data  # the run id is only in the API answer


def test_a_fixed_folder_name_can_be_given(tmp_path: Path) -> None:
    """save_run(..., name=...) uses that name instead of owner_repo_sha_time."""
    saved = save_run(result_with("json"), tmp_path, name="python1_flask")
    assert saved.folder == tmp_path / "python1_flask"
    assert saved.run_id == "python1_flask"
