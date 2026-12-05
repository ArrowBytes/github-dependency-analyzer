"""Saves one run's files into its own folder under output/ (spec 5.12).

output/<owner>_<repo>_<shortsha>_<YYYY-MM-DD_HHMM>/
    analysis.json          (output "both" or "json")
    report.html            (output "both" or "report")
    graphs/*.png, *.svg    (with the report)

The folder name is also the run id used by the download route. If two runs of the same
commit start in the same minute, the second folder gets "_2" (and so on), so a run never
overwrites another.
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from analyzer.models import AnalysisResult, Snapshot
from analyzer.output.html_report import REPORT_FILE_NAME, write_report
from analyzer.output.images import write_images
from analyzer.output.json_writer import JSON_FILE_NAME, write_json

WRITES_JSON = ("both", "json")
WRITES_REPORT = ("both", "report")


@dataclass
class SavedRun:
    """Where a run was saved: its id (the folder name), the folder and the files in it.

    files are relative to the folder, e.g. ['analysis.json', 'report.html', 'graphs/overview.png'].
    """

    run_id: str
    folder: Path
    files: list[str] = field(default_factory=list)


def run_folder_name(snapshot: Snapshot) -> str:
    """Folder name '<owner>_<repo>_<shortsha>_<YYYY-MM-DD_HHMM>' for one run."""
    analyzed = datetime.fromisoformat(snapshot.analyzed_at)
    return f"{snapshot.owner}_{snapshot.repo}_{snapshot.short_sha}_{analyzed:%Y-%m-%d_%H%M}"


def new_run_folder(output_root: Path, name: str) -> Path:
    """Create and return output_root/name, or name_2, name_3, ... if it already exists."""
    output_root.mkdir(parents=True, exist_ok=True)
    folder, number = output_root / name, 1
    while True:
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1
            folder = output_root / f"{name}_{number}"


def save_run(result: AnalysisResult, output_root: Path, name: str = "") -> SavedRun:
    """Write the files the 'output' setting asks for into a new run folder.

    name: the folder name to use instead of the usual one (the samples script gives each
    scenario a fixed name, e.g. 'python1_flask').
    """
    folder = new_run_folder(output_root, name or run_folder_name(result.snapshot))
    saved = SavedRun(run_id=folder.name, folder=folder)
    if result.config.output in WRITES_JSON:
        write_json(result, folder)
        saved.files.append(JSON_FILE_NAME)
    if result.config.output in WRITES_REPORT:
        images = write_images(result, folder)
        write_report(result, folder, images)
        saved.files += [REPORT_FILE_NAME, *images]
    return saved
