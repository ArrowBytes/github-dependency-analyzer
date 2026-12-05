"""Turns an AnalysisResult into JSON and saves it as analysis.json in a run folder."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from analyzer.models import AnalysisResult

SCHEMA_VERSION = "1.0"
JSON_FILE_NAME = "analysis.json"
# discovery's counts and monorepo answer are in "summary"; "discovery" keeps the details
DISCOVERY_DETAILS = ("repo_docker_files", "not_analyzed", "log")


def result_to_dict(result: AnalysisResult) -> dict[str, Any]:
    """Convert the result into plain dicts/lists (ready for JSON), adding the version and stamp.

    Sections, in order (spec 5.12): schema_version, snapshot (with its one-line stamp),
    config, summary, projects, discovery (log and files not analyzed), dependencies,
    observations, graphs, limitations, issues.
    """
    data = {"schema_version": SCHEMA_VERSION, **asdict(result)}
    data["snapshot"]["stamp"] = result.snapshot.stamp()
    data["discovery"] = {key: data["discovery"][key] for key in DISCOVERY_DETAILS}
    return data


def write_json(result: AnalysisResult, folder: Path) -> Path:
    """Write analysis.json into folder (the run folder); return the file's path."""
    path = folder / JSON_FILE_NAME
    text = json.dumps(result_to_dict(result), indent=2, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")
    return path
