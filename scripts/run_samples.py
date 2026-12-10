"""Runs the real-repository test scenarios (spec 5.14) and writes the sample outputs (spec 5.15):

- samples/<scenario>/   one folder per scenario: analysis.json, report.html and graphs/ for a
                        successful run; error.json (what the page shows) for an invalid one
- samples/README.md     an index of the folders
- test_results.xlsx     sheet "Real repositories": one row per scenario (scenario, URL, commit
                        SHA, expected, actual, pass/fail, notes, output folder); sheet
                        "Automated tests": the pytest results, by area

Run it from the project folder (needs internet; uses GITHUB_TOKEN from .env if present):

    .venv/bin/python scripts/run_samples.py

Each run replaces the sample folders, so the samples always match the current code. Like the
app, it only reads repositories through the GitHub API and raw file downloads; nothing is
cloned and no repository code is run.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:  # so 'import analyzer' works when run as a script
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.config import AnalysisConfig  # noqa: E402
from analyzer.errors import AnalyzerError  # noqa: E402
from analyzer.github_client import GitHubClient  # noqa: E402
from analyzer.models import AnalysisResult  # noqa: E402
from analyzer.output.run_folder import save_run  # noqa: E402
from analyzer.pipeline import analyze  # noqa: E402

SAMPLES = PROJECT_ROOT / "samples"
SHEET_FILE = PROJECT_ROOT / "test_results.xlsx"
ERROR_FILE = "error.json"
PASS, FAIL = "PASS", "FAIL"


@dataclass(frozen=True)
class Scenario:
    """One real-repository test case.

    expected_error: the error code the run must stop with ("" = it must succeed). For a
    successful run: expected_types are the project types that must be found, and min_projects
    the least number of projects (monorepo: more than one).
    """

    name: str
    url: str
    folder: str
    expected: str
    expected_error: str = ""
    expected_types: tuple[str, ...] = ()
    min_projects: int = 1
    note: str = ""


SCENARIOS = [
    Scenario(
        "Python 1",
        "https://github.com/pallets/flask",
        "python1_flask",
        "Python project(s) found; dependencies from pyproject.toml + uv.lock, imports observed.",
        expected_types=("python",),
    ),
    Scenario(
        "Python 2",
        "https://github.com/psf/requests",
        "python2_requests",
        "Python project(s) found; dependencies from pyproject.toml and requirements files.",
        expected_types=("python",),
    ),
    Scenario(
        "Node 1",
        "https://github.com/expressjs/express",
        "node1_express",
        "Node project found; dependencies from package.json, imports observed (no lockfile).",
        expected_types=("node",),
    ),
    Scenario(
        "Node 2",
        "https://github.com/heroku/node-js-getting-started",
        "node2_nodejs_getting_started",
        "Small Node app with package-lock.json: exact versions, so High confidence is possible.",
        expected_types=("node",),
        note="The repository was renamed; GitHub forwards the old name to "
        "heroku/nodejs-getting-started.",
    ),
    Scenario(
        "Mixed / monorepo",
        "https://github.com/fastapi/full-stack-fastapi-template",
        "mixed_fastapi_template",
        "Monorepo with Python and Node projects and Docker / Compose files.",
        expected_types=("python", "node", "docker"),
        min_projects=2,
    ),
    Scenario(
        "Invalid 1",
        "https://github.com/octo-nobody-xyz/this-repo-does-not-exist-123",
        "invalid1_missing_repo",
        "Stops with RepoNotFoundOrPrivate (HTTP 404) and a hint.",
        expected_error="RepoNotFoundOrPrivate",
    ),
    Scenario(
        "Invalid 2",
        "https://gitlab.com/gitlab-org/gitlab",
        "invalid2_not_github",
        "Stops with InvalidURL (HTTP 400): only github.com links are accepted.",
        expected_error="InvalidURL",
        note="The page stops this link before sending it; the server gives the same answer.",
    ),
    Scenario(
        "Unsupported",
        "https://github.com/spf13/cobra",
        "unsupported_go_cobra",
        "Go-only repository: stops with UnsupportedRepo (HTTP 422).",
        expected_error="UnsupportedRepo",
    ),
]

# Which requirement area each test file covers (for the "Automated tests" sheet).
TEST_AREAS = {
    "Discovery": ["test_discovery"],
    "GitHub client, URL and errors": ["test_github_client", "test_url_parser"],
    "Parsers": [
        "test_python_requirements",
        "test_python_pyproject",
        "test_python_pipfile",
        "test_python_locks",
        "test_python_setup",
        "test_node_package_json",
        "test_node_locks",
        "test_node_yarn",
        "test_node_pnpm",
        "test_npm_spec",
        "test_docker",
        "test_parser_common",
        "test_manifests",
    ],
    "Import scanners": ["test_python_imports", "test_js_imports", "test_sources"],
    "Normalization and mapping": ["test_mapping"],
    "Reconciliation and version status": [
        "test_reconcile",
        "test_conflicts",
        "test_confidence",
        "test_categories",
    ],
    "Observations": ["test_observations"],
    "Outputs (JSON, report, graphs)": [
        "test_summary",
        "test_json_writer",
        "test_graphs",
        "test_images",
        "test_html_report",
        "test_palette",
        "test_run_folder",
    ],
    "Configuration": ["test_config", "test_config_examples"],
    "End to end (golden files)": ["test_pipeline", "test_golden"],
    "Web app": ["test_app", "test_page"],
    "Tooling and documentation": [
        "test_smoke",
        "test_run_samples",
        "test_export_chat_logs",
        "test_docs",
    ],
}


@dataclass
class Outcome:
    """What happened in one scenario: the row of the results sheet."""

    scenario: Scenario
    sha: str
    actual: str
    passed: bool
    notes: list[str] = field(default_factory=list)


@dataclass
class FileTestResult:
    """pytest's results for one test file."""

    area: str
    file: str
    tests: int
    failed: int


def check(scenario: Scenario, result: AnalysisResult) -> list[str]:
    """What a successful run got wrong for this scenario (empty: nothing, it passes)."""
    summary = result.summary
    problems = []
    if scenario.expected_error:
        problems.append(f"expected {scenario.expected_error}, but the analysis succeeded")
    missing = sorted(set(scenario.expected_types) - set(summary.project_types))
    if missing:
        problems.append(f"no {', '.join(missing)} project found")
    if summary.project_count < scenario.min_projects:
        problems.append(f"only {summary.project_count} project(s)")
    if summary.dependency_count == 0:
        problems.append("no dependencies found")
    return problems


def describe(result: AnalysisResult) -> str:
    """The 'actual' text of a successful run."""
    summary = result.summary
    statuses = "; ".join(f"{status}: {count}" for status, count in summary.by_status.items())
    observations = sum(summary.observations.values())
    return (
        f"{summary.project_count} project(s) ({', '.join(summary.project_types)}); "
        f"{summary.dependency_count} dependencies ({statuses}); "
        f"overall confidence {summary.overall_confidence.level}; "
        f"{observations} observations; {summary.api_usage.calls_used} API calls"
    )


def run_scenario(
    scenario: Scenario,
    make_client: Callable[[], GitHubClient],
    samples_root: Path,
    config: AnalysisConfig | None = None,
) -> Outcome:
    """Analyze one scenario's URL, save its sample folder and judge the result."""
    folder = samples_root / scenario.folder
    if folder.exists():
        shutil.rmtree(folder)  # our own generated folder: replaced on every run
    try:
        result = analyze(scenario.url, config or AnalysisConfig(), make_client())
    except AnalyzerError as error:
        folder.mkdir(parents=True)
        error_data = {
            "url": scenario.url,
            "error": error.to_dict(),
            "http_status": error.http_status,
        }
        (folder / ERROR_FILE).write_text(json.dumps(error_data, indent=2) + "\n", encoding="utf-8")
        passed = error.code == scenario.expected_error
        notes = [scenario.note] if scenario.note else []
        if not passed:
            notes.append(f"expected {scenario.expected_error or 'a successful analysis'}")
        notes.append(f"Hint shown: {error.hint}")
        return Outcome(scenario, "", f"{error.code}: {error.message}", passed, notes)
    save_run(result, samples_root, name=scenario.folder)
    problems = check(scenario, result)
    notes = [scenario.note] if scenario.note else []
    notes += [f"Problem: {problem}" for problem in problems]
    notes += [
        f"Overall confidence: {reason}" for reason in result.summary.overall_confidence.reasons
    ]
    return Outcome(scenario, result.snapshot.sha, describe(result), not problems, notes)


def area_of(test_file: str) -> str:
    """The requirement area of a test file ('Other' if it is not in TEST_AREAS)."""
    for area, files in TEST_AREAS.items():
        if test_file in files:
            return area
    return "Other"


def read_junit(xml_text: str) -> list[FileTestResult]:
    """Count tests and failures per test file in pytest's JUnit XML report, in area order."""
    counts: dict[str, list[int]] = {}
    for case in ElementTree.fromstring(xml_text).iter("testcase"):
        test_file = (
            case.get("classname", "").split(".")[1] if "." in case.get("classname", "") else ""
        )
        if not test_file:
            continue
        tests_failed = counts.setdefault(test_file, [0, 0])
        tests_failed[0] += 1
        if case.find("failure") is not None or case.find("error") is not None:
            tests_failed[1] += 1
    order = [name for files in TEST_AREAS.values() for name in files]
    files = sorted(
        counts, key=lambda name: (order.index(name) if name in order else len(order), name)
    )
    return [FileTestResult(area_of(name), f"tests/{name}.py", *counts[name]) for name in files]


def run_unit_tests() -> list[FileTestResult]:
    """Run the offline test suite (our own tests) and read its results."""
    with tempfile.TemporaryDirectory() as temporary:
        report = Path(temporary) / "pytest.xml"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ],
            cwd=PROJECT_ROOT,
            check=False,
        )
        return read_junit(report.read_text(encoding="utf-8"))


HEADER_FILL = PatternFill("solid", start_color="DDE6F2")
RESULT_FILLS = {
    PASS: PatternFill("solid", start_color="D9EAD3"),
    FAIL: PatternFill("solid", start_color="F4CCCC"),
}
FONT = Font(name="Arial", size=10)
BOLD = Font(name="Arial", size=10, bold=True)
TITLE = Font(name="Arial", size=13, bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")


def write_table(sheet: Worksheet, first_row: int, headers: list[str], rows: list[list]) -> int:
    """Write a header row and data rows from first_row; return the row after the table."""
    for column, header in enumerate(headers, start=1):
        cell = sheet.cell(first_row, column, header)
        cell.font, cell.fill, cell.alignment = BOLD, HEADER_FILL, WRAP
    for offset, values in enumerate(rows, start=1):
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(first_row + offset, column, value)
            cell.font, cell.alignment = FONT, WRAP
    sheet.freeze_panes = sheet.cell(first_row + 1, 1)
    return first_row + len(rows) + 1


def write_sheet(
    outcomes: list[Outcome], unit_tests: list[FileTestResult], path: Path, run_at: str
) -> None:
    """Write test_results.xlsx: the real-repository rows and the automated test counts."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Real repositories"
    sheet["A1"], sheet["A1"].font = "Real-repository test results", TITLE
    sheet["A2"] = (
        f"Made by scripts/run_samples.py on {run_at} with the default settings. The commit SHA "
        "pins exactly what was analyzed; each output folder is in samples/."
    )
    sheet["A2"].font = FONT
    headers = [
        "Scenario",
        "URL",
        "Commit SHA",
        "Expected",
        "Actual",
        "Pass/Fail",
        "Notes",
        "Output folder",
    ]
    rows = [
        [
            outcome.scenario.name,
            outcome.scenario.url,
            outcome.sha or "(none: stopped before a commit was read)",
            outcome.scenario.expected,
            outcome.actual,
            PASS if outcome.passed else FAIL,
            "\n".join(outcome.notes),
            f"samples/{outcome.scenario.folder}/",
        ]
        for outcome in outcomes
    ]
    end = write_table(sheet, 4, headers, rows)
    for row in range(5, end):
        result = sheet.cell(row, 6)
        result.fill, result.font = RESULT_FILLS[result.value], BOLD
    sheet.cell(end + 1, 5, "Scenarios passed").font = BOLD
    passed = sheet.cell(
        end + 1, 6, f'=COUNTIF(F5:F{end - 1},"{PASS}")&" of "&COUNTA(F5:F{end - 1})'
    )
    passed.font = BOLD
    for column, width in zip("ABCDEFGH", [16, 34, 24, 40, 55, 10, 60, 30], strict=True):
        sheet.column_dimensions[column].width = width

    tests = book.create_sheet("Automated tests")
    tests["A1"], tests["A1"].font = "Automated tests (pytest, offline)", TITLE
    tests["A2"] = (
        f"Run by scripts/run_samples.py on {run_at}. Live GitHub tests (pytest -m live) are not "
        "counted here."
    )
    tests["A2"].font = FONT
    test_rows = [[r.area, r.file, r.tests, r.tests - r.failed, r.failed] for r in unit_tests]
    end = write_table(tests, 4, ["Area", "Test file", "Tests", "Passed", "Failed"], test_rows)
    tests.cell(end, 2, "Total").font = BOLD
    for column in "CDE":
        total = tests[f"{column}{end}"]
        total.value, total.font = f"=SUM({column}5:{column}{end - 1})", BOLD
    for column, width in zip("ABCDE", [36, 40, 10, 10, 10], strict=True):
        tests.column_dimensions[column].width = width
    book.calculation.fullCalcOnLoad = True  # the totals are formulas: computed on opening
    book.save(path)


def write_index(outcomes: list[Outcome], path: Path, run_at: str) -> None:
    """samples/README.md: what each sample folder holds."""
    lines = [
        "# Sample outputs",
        "",
        f"Made by `scripts/run_samples.py` on {run_at} (default settings). Results for each",
        "scenario are also in `test_results.xlsx`. Successful runs hold `analysis.json`,",
        "`report.html` (open it in a browser; works offline) and `graphs/` (PNG + SVG);",
        "invalid ones hold `error.json`, the error the page shows.",
        "",
        "| Scenario | Repository | Commit | Result | Folder |",
        "|---|---|---|---|---|",
    ]
    for outcome in outcomes:
        commit = outcome.sha[:7] or "-"
        result = PASS if outcome.passed else FAIL
        folder = outcome.scenario.folder
        lines.append(
            f"| {outcome.scenario.name} | {outcome.scenario.url} | {commit} | {result} | "
            f"[{folder}/]({folder}/) |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    """Run every scenario and the unit tests; write the samples and the sheet."""
    run_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    outcomes = []
    for scenario in SCENARIOS:
        print(f"{scenario.name}: {scenario.url} ...", flush=True)
        outcome = run_scenario(scenario, GitHubClient.from_env, SAMPLES)
        print(f"  {PASS if outcome.passed else FAIL}: {outcome.actual}", flush=True)
        outcomes.append(outcome)
    write_index(outcomes, SAMPLES / "README.md", run_at)
    print("Running the automated tests ...", flush=True)
    unit_tests = run_unit_tests()
    write_sheet(outcomes, unit_tests, SHEET_FILE, run_at)
    print(f"Wrote {SHEET_FILE.name} and {len(outcomes)} folders in samples/.")
    return 0 if all(outcome.passed for outcome in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
