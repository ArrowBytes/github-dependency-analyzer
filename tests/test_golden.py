"""Golden-file tests: the whole analysis.json for three fixture repos, compared with a saved copy.

A "golden file" is a reviewed copy of the expected output. Any change to the output, even
one that is not checked anywhere else, makes this test fail, so it shows up in review.

When a change to the output is intended, refresh the files and review the diff:

    UPDATE_GOLDEN=1 pytest tests/test_golden.py

The time of the run is the only thing that changes between runs, so it is replaced by a
fixed placeholder before comparing.
"""

import json
import os
from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.output.json_writer import result_to_dict
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"
GOLDEN_DIR = Path(__file__).parent / "golden"
REPOS = ["python_full", "node_full", "mixed_monorepo"]
FIXED_TIME = "<analyzed_at>"


def normalized_output(repo: str) -> str:
    """The analysis.json text for a fixture repo, with the run time replaced."""
    data = result_to_dict(analyze(URL, client=FakeGitHubClient(FIXTURE_REPOS / repo)))
    snapshot = data["snapshot"]
    before, _, _ = snapshot["stamp"].rpartition(", analyzed ")
    snapshot["stamp"] = f"{before}, analyzed {FIXED_TIME}"
    snapshot["analyzed_at"] = FIXED_TIME
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


@pytest.mark.parametrize("repo", REPOS)
def test_output_matches_golden_file(repo: str) -> None:
    """The output is exactly the reviewed golden file (UPDATE_GOLDEN=1 rewrites it)."""
    path = GOLDEN_DIR / f"{repo}.json"
    actual = normalized_output(repo)
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN_DIR.mkdir(exist_ok=True)
        path.write_text(actual, encoding="utf-8")
    assert path.exists(), f"missing {path.name}: run UPDATE_GOLDEN=1 pytest tests/test_golden.py"
    assert actual == path.read_text(encoding="utf-8"), (
        f"{repo} output changed; if intended, run UPDATE_GOLDEN=1 pytest tests/test_golden.py "
        "and review the diff"
    )


def test_output_is_repeatable() -> None:
    """Two runs give the same output (after the run time is replaced)."""
    assert normalized_output("node_full") == normalized_output("node_full")
