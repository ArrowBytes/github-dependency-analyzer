"""Live tests against the real GitHub. Skipped by default; run with: pytest -m live"""

import pytest

from analyzer.pipeline import analyze

LIVE_REPO = "openai/whisper"


@pytest.mark.live
def test_live_repo_with_root_requirements() -> None:
    """A real public repo is pinned to a commit and its root requirements.txt is read."""
    result = analyze(f"https://github.com/{LIVE_REPO}")
    sha = result.snapshot.sha
    assert len(sha) == 40
    assert result.dependencies, "expected the repo's root requirements.txt to list packages"
    first_link = result.dependencies[0].evidence[0].file_url
    assert first_link.startswith(f"https://github.com/{LIVE_REPO}/blob/{sha}/requirements.txt#L")
