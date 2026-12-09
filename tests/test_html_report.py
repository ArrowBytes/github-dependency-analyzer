"""Tests for the self-contained HTML report (spec 5.12): sections, offline, escaping."""

from html.parser import HTMLParser
from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient

from analyzer.confidence import POINTS_DECLARED, POINTS_LOCKFILE
from analyzer.models import AnalysisResult
from analyzer.output.html_report import GRAPHS_SCRIPT, own_file, render_report, write_report
from analyzer.pipeline import analyze

URL = "https://github.com/octo/demo"
SECTION_IDS = [
    "summary",
    "limitations",
    "scoring",
    "projects",
    "dependencies",
    "observations",
    "graphs",
    "evidence",
]
EVIL_NAME = "<img src=x onerror=alert(1)>"
EVIL_LINE = "</script><script>alert('x')</script>"


def result_for(repo: str) -> AnalysisResult:
    """Analyze a fixture repo offline."""
    return analyze(URL, client=FakeGitHubClient(FIXTURE_REPOS / repo))


class Links(HTMLParser):
    """Collects every tag, id and src / href attribute of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.ids: list[str] = []
        self.sources: list[str] = []
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Remember the tag and its interesting attributes."""
        self.tags.append(tag)
        for name, value in attrs:
            if name == "id":
                self.ids.append(value or "")
            elif name == "src":
                self.sources.append(value or "")
            elif name == "href":
                self.hrefs.append(value or "")


def parse(html: str) -> Links:
    """Parse a report."""
    links = Links()
    links.feed(html)
    return links


@pytest.fixture(scope="module")
def mixed_report() -> str:
    """The report of the mixed_monorepo fixture."""
    return render_report(result_for("mixed_monorepo"), ["graphs/overview.png"])


def test_report_has_every_section_in_order(mixed_report: str) -> None:
    """The 9 sections of spec 5.12: stamp, then the 8 headed sections in order."""
    assert "Analysis of octo/demo @ main, commit abc1234" in mixed_report
    ids = parse(mixed_report).ids
    assert [i for i in ids if i in SECTION_IDS] == SECTION_IDS
    assert "project-graph" in ids and "evidence-graph" in ids


def test_report_works_offline(mixed_report: str) -> None:
    """Nothing is loaded from elsewhere: no src at all, no stylesheet links, and every link
    is to a place in the report or to GitHub."""
    links = parse(mixed_report)
    assert links.sources == []
    assert "link" not in links.tags
    assert all(h.startswith(("#", "https://github.com/")) for h in links.hrefs)
    assert "vis.Network" in mixed_report  # the library is inside the file


def test_report_lists_rows_observations_and_evidence(mixed_report: str) -> None:
    """Each dependency has a row and an appendix entry with GitHub line links."""
    result = result_for("mixed_monorepo")
    links = parse(mixed_report)
    for index in range(1, len(result.dependencies) + 1):
        assert f"dep-{index}" in links.ids
        assert f"#dep-{index}" in links.hrefs
    first = result.dependencies[0].evidence[0]
    assert first.file_url in links.hrefs
    assert "Dependency-management observations, not vulnerability findings." in mixed_report
    assert '"Declared but not observed" is not proof the dependency is unused' in mixed_report


def test_scoring_table_comes_from_the_rules(mixed_report: str) -> None:
    """The 'How we score' points are the ones confidence.py uses."""
    assert f'<td class="number">{POINTS_DECLARED}</td>' in mixed_report
    assert f'<td class="number">{POINTS_LOCKFILE}</td>' in mixed_report
    assert "80–100" in mixed_report


def test_repository_text_is_escaped() -> None:
    """A package name or line with HTML in it shows as text and cannot run a script."""
    result = result_for("python_basic")
    result.dependencies[0].name = EVIL_NAME
    result.dependencies[0].evidence[0].line_text = EVIL_LINE
    result.graphs.project.nodes[-1].label = EVIL_LINE
    html = render_report(result, [])
    assert EVIL_NAME not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert EVIL_LINE not in html
    assert "\\u003c/script\\u003e" in html  # inside the graph data
    assert html.count("<script>") == 2  # only our two blocks


def test_incomplete_run_is_flagged() -> None:
    """An INCOMPLETE run says so at the top of the summary."""
    result = result_for("python_basic")
    result.summary.incomplete = True
    result.summary.missed_files = ["requirements.txt"]
    assert "<strong>INCOMPLETE:</strong> 1 file(s)" in render_report(result, [])


def test_report_uses_the_shared_graph_script(mixed_report: str) -> None:
    """static/graphs.js (also used by the analyzer page) is inside the report, called with the
    graph data, the colours, the status shapes and the node limit for opening on one project."""
    assert own_file(GRAPHS_SCRIPT) in mixed_report
    assert "showGraphs({" in mixed_report
    assert '"Conflicting declaration": "star"' in mixed_report
    assert ', "unknown": "#7b8494"}, 400);' in mixed_report


def test_report_shows_status_shapes_not_only_colours(mixed_report: str) -> None:
    """Statuses in the summary, the table and the legend carry their shape symbol (the same
    shape as the graph node), so the report never relies on colour alone."""
    assert 'class="swatch"' not in mixed_report
    assert 'aria-hidden="true">\u25cf</span>Declared and observed' in mixed_report
    assert "shape-file" in mixed_report


def test_write_report(tmp_path: Path) -> None:
    """write_report saves report.html in the folder."""
    path = write_report(result_for("python_basic"), tmp_path, [])
    assert path == tmp_path / "report.html"
    assert path.read_text(encoding="utf-8").startswith("<!doctype html>")


@pytest.mark.parametrize("text", ["x</script>y", "a</STYLE>b"])
def test_own_file_refuses_closing_tags(tmp_path: Path, text: str) -> None:
    """A file that could end the <script> / <style> block early is never inlined."""
    path = tmp_path / "bad.js"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be inlined"):
        own_file(path)
