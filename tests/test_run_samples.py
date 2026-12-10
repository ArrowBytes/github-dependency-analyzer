"""Tests for scripts/run_samples.py, offline: scenarios run against the fixture mini-repos."""

import json
from dataclasses import replace
from pathlib import Path

from fake_github import FIXTURE_REPOS, FakeGitHubClient
from openpyxl import load_workbook

from scripts.run_samples import (
    FAIL,
    PASS,
    SCENARIOS,
    TEST_AREAS,
    FileTestResult,
    Outcome,
    Scenario,
    read_junit,
    run_scenario,
    write_index,
    write_sheet,
)

TESTS_FOLDER = Path(__file__).resolve().parent
MIXED = Scenario(
    "Mixed / monorepo",
    "https://github.com/octo/demo",
    "mixed",
    "Python and Node projects.",
    expected_types=("python", "node"),
    min_projects=2,
)


def fake(repo: str, **options: object):
    """A client factory serving one fixture repo."""
    return lambda: FakeGitHubClient(FIXTURE_REPOS / repo, **options)


def test_scenarios_cover_the_required_cases() -> None:
    """Spec 5.14: 2 Python, 2 Node, 1 mixed, and at least 2 invalid / unsupported cases."""
    names = [scenario.name for scenario in SCENARIOS]
    assert sum(name.startswith("Python") for name in names) == 2
    assert sum(name.startswith("Node") for name in names) == 2
    assert sum(name.startswith("Mixed") for name in names) == 1
    assert sum(bool(scenario.expected_error) for scenario in SCENARIOS) >= 2
    assert len({scenario.folder for scenario in SCENARIOS}) == len(SCENARIOS)


def test_every_test_file_has_an_area() -> None:
    """Each test file is listed once in TEST_AREAS (live tests are not run by the script).
    A listed file may be absent: the public copy leaves out the chat-log exporter's tests."""
    listed = [name for files in TEST_AREAS.values() for name in files]
    assert len(listed) == len(set(listed))
    on_disk = {path.stem for path in TESTS_FOLDER.glob("test_*.py")} - {"test_live_github"}
    assert on_disk <= set(listed)


def test_successful_scenario_saves_its_folder(tmp_path: Path) -> None:
    """A run that finds what was expected passes and saves JSON, report and graphs."""
    outcome = run_scenario(MIXED, fake("mixed_monorepo"), tmp_path)
    assert outcome.passed
    assert outcome.sha.startswith("abc1234")
    assert "overall confidence" in outcome.actual
    folder = tmp_path / "mixed"
    assert (folder / "analysis.json").is_file() and (folder / "report.html").is_file()
    assert (folder / "graphs" / "overview.png").is_file()


def test_scenario_folder_is_replaced(tmp_path: Path) -> None:
    """Running again replaces the folder (no 'mixed_2'), so samples match the latest code."""
    run_scenario(MIXED, fake("mixed_monorepo"), tmp_path)
    (tmp_path / "mixed" / "old.txt").write_text("stale", encoding="utf-8")
    run_scenario(MIXED, fake("mixed_monorepo"), tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["mixed"]
    assert not (tmp_path / "mixed" / "old.txt").exists()


def test_missing_project_type_fails(tmp_path: Path) -> None:
    """A Python-only result fails a scenario that needs a Node project, and says why."""
    outcome = run_scenario(MIXED, fake("python_basic"), tmp_path)
    assert not outcome.passed
    assert "Problem: no node project found" in outcome.notes


def test_expected_error_passes_and_is_saved(tmp_path: Path) -> None:
    """An invalid case passes when it stops with the expected error; error.json is saved."""
    scenario = replace(MIXED, folder="missing", expected_error="RepoNotFoundOrPrivate")
    outcome = run_scenario(scenario, fake("python_basic", private=True), tmp_path)
    assert outcome.passed
    assert outcome.sha == ""
    assert outcome.actual.startswith("RepoNotFoundOrPrivate: ")
    saved = json.loads((tmp_path / "missing" / "error.json").read_text(encoding="utf-8"))
    assert saved["error"]["code"] == "RepoNotFoundOrPrivate"
    assert saved["http_status"] == 404


def test_invalid_url_never_reaches_github(tmp_path: Path) -> None:
    """The non-GitHub case stops at the URL check, before any client call."""
    scenario = next(s for s in SCENARIOS if s.expected_error == "InvalidURL")

    def no_client() -> FakeGitHubClient:
        """The URL check comes first, so the client is made but never asked anything."""
        return FakeGitHubClient(tmp_path / "nothing-here")

    outcome = run_scenario(scenario, no_client, tmp_path)
    assert outcome.passed


def test_unexpected_success_fails(tmp_path: Path) -> None:
    """An 'invalid' scenario that analyzes fine is a FAIL."""
    scenario = replace(MIXED, expected_error="UnsupportedRepo")
    assert not run_scenario(scenario, fake("mixed_monorepo"), tmp_path).passed


JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.test_mapping" name="test_a"/>
  <testcase classname="tests.test_mapping" name="test_b"><failure message="x"/></testcase>
  <testcase classname="tests.test_discovery" name="test_c"/>
  <testcase classname="tests.test_new_thing" name="test_d"><error message="y"/></testcase>
</testsuite></testsuites>"""


def test_read_junit_counts_per_file_in_area_order() -> None:
    """Tests and failures per file; files in TEST_AREAS order, unknown files last as 'Other'."""
    assert read_junit(JUNIT) == [
        FileTestResult("Discovery", "tests/test_discovery.py", 1, 0),
        FileTestResult("Normalization and mapping", "tests/test_mapping.py", 2, 1),
        FileTestResult("Other", "tests/test_new_thing.py", 1, 1),
    ]


def test_write_sheet(tmp_path: Path) -> None:
    """Both sheets with the spec's columns, PASS / FAIL cells and formula totals."""
    outcomes = [
        Outcome(SCENARIOS[0], "a" * 40, "1 project(s)", True, ["note one", "note two"]),
        Outcome(SCENARIOS[5], "", "RepoNotFoundOrPrivate: gone", False, []),
    ]
    unit = [FileTestResult("Discovery", "tests/test_discovery.py", 3, 1)]
    path = tmp_path / "results.xlsx"
    write_sheet(outcomes, unit, path, "2026-12-06 10:00 UTC")
    book = load_workbook(path)
    real = book["Real repositories"]
    assert [cell.value for cell in real[4]] == [
        "Scenario",
        "URL",
        "Commit SHA",
        "Expected",
        "Actual",
        "Pass/Fail",
        "Notes",
        "Output folder",
    ]
    assert real["A5"].value == "Python 1"
    assert real["F5"].value == PASS and real["F6"].value == FAIL
    assert real["G5"].value == "note one\nnote two"
    assert real["H6"].value == "samples/invalid1_missing_repo/"
    assert real["F8"].value == '=COUNTIF(F5:F6,"PASS")&" of "&COUNTA(F5:F6)'
    tests = book["Automated tests"]
    assert [cell.value for cell in tests[5]] == ["Discovery", "tests/test_discovery.py", 3, 2, 1]
    assert tests["C6"].value == "=SUM(C5:C5)"


def test_write_index(tmp_path: Path) -> None:
    """samples/README.md lists each folder with its commit and result."""
    outcomes = [Outcome(SCENARIOS[0], "abcdef1234" + "0" * 30, "x", True)]
    path = tmp_path / "README.md"
    write_index(outcomes, path, "2026-12-06 10:00 UTC")
    text = path.read_text(encoding="utf-8")
    assert "| Python 1 | https://github.com/pallets/flask | abcdef1 | PASS |" in text
    assert "[python1_flask/](python1_flask/)" in text
