"""Tests for the analyzer page (spec 5.1): its Advanced options, its sections, tabs, styles and
the scripts it loads. The page's JavaScript itself is checked in the browser (see PROGRESS.md)."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient
from flask.testing import FlaskClient

from analyzer.config import ECOSYSTEMS, OPTION_NAMES, OUTPUT_FORMATS, AnalysisConfig
from analyzer.output.html_report import BIG_GRAPH_NODES
from app import create_app

BASIC_REPO = FIXTURE_REPOS / "python_basic"
URL = "https://github.com/octo/demo"
RESULT_IDS = [
    "snapshot-stamp",
    "downloads",
    "overall-level",
    "overall-reasons",
    "summary-rows",
    "limitations",
    "dependency-rows",
    "observations",
    "graph-project",
    "project-graph",
    "evidence-graph",
    "projects",
    "not-analyzed",
    "issues",
    "settings-rows",
    "incomplete",
    "card-dependencies",
    "card-observations",
    "card-projects",
    "card-files",
    "card-dependencies-strip",
    "chart-status",
    "chart-confidence",
    "chart-certainty",
    "chart-project",
]
HELP_KEYS = {
    "include_dev",
    "include_tests",
    "analyze_imports",
    "ecosystem",
    "output",
    "max_source_files",
    "max_file_size_mb",
    "subfolder",
    "dependencies",
    "overall",
    "observations",
    "projects",
    "files",
    "certainty",
    "status",
    "confidence",
    "purpose",
    "graphs",
}
TABS = ["dependencies", "observations", "graphs", "projects", "limitations"]


class Fields(HTMLParser):
    """Collects the form fields, element ids and script sources of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, str | None]] = {}
        self.options: dict[str, list[tuple[str, bool]]] = {}
        self.ids: list[str] = []
        self.scripts: list[str] = []
        self.stylesheets: list[str] = []
        self.roles: dict[str, list[dict[str, str | None]]] = {}
        self.theme = ""
        self.select = ""
        self.info_buttons: list[dict[str, str | None]] = []
        self.help_texts: dict[str, bool] = {}
        self.label_targets: list[str] = []
        self.sort_keys: list[str] = []
        self.filter_keys: list[str] = []
        self.sort_headers: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Remember named fields (with their attributes), select options, ids and scripts."""
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"] or "")
        name = values.get("name")
        if tag in ("input", "select") and name:
            self.fields[name] = values
            if tag == "select":
                self.select = name
                self.options[name] = []
        if tag == "option" and self.select:
            self.options[self.select].append((values["value"] or "", "selected" in values))
        if tag == "script" and values.get("src"):
            self.scripts.append(values["src"] or "")
        if tag == "link" and values.get("rel") == "stylesheet":
            self.stylesheets.append(values["href"] or "")
        if "role" in values:
            self.roles.setdefault(values["role"] or "", []).append(values)
        if tag == "html":
            self.theme = values.get("data-theme") or ""
        classes = (values.get("class") or "").split()
        if tag == "button" and "info" in classes:
            self.info_buttons.append(values)
        if "help" in classes:
            self.help_texts[values["id"] or ""] = "hidden" in values
        if tag == "button" and "sort" in classes:
            self.sort_keys.append(values.get("data-sort") or "")
        if tag == "select" and values.get("data-filter"):
            self.filter_keys.append(values["data-filter"] or "")
        if tag == "th" and "aria-sort" in values:
            self.sort_headers.append(values["aria-sort"] or "")
        if tag == "label" and values.get("for"):
            self.label_targets.append(values["for"] or "")

    def handle_endtag(self, tag: str) -> None:
        """Leave a select."""
        if tag == "select":
            self.select = ""


def page(tmp_path: Path, yaml_text: str | None = None) -> Fields:
    """GET / and parse it; yaml_text, if given, is the config file the app reads."""
    yaml_path = None
    if yaml_text is not None:
        yaml_path = tmp_path / "settings.yaml"
        yaml_path.write_text(yaml_text, encoding="utf-8")
    app = create_app(
        client_factory=lambda: FakeGitHubClient(BASIC_REPO),
        output_root=tmp_path / "output",
        config_file_finder=lambda: yaml_path,
    )
    response = app.test_client().get("/")
    assert response.status_code == 200
    fields = Fields()
    fields.feed(response.get_data(as_text=True))
    return fields


def test_every_option_field_is_a_real_option(tmp_path: Path) -> None:
    """Each field the page sends has the name of an AnalysisConfig option (spec 5.1 list)."""
    fields = page(tmp_path).fields
    assert set(fields) == {
        "include_dev",
        "include_tests",
        "analyze_imports",
        "ecosystem",
        "output",
        "max_source_files",
        "max_file_size_mb",
        "subfolder",
    }
    assert set(fields) <= set(OPTION_NAMES)


def test_choices_match_the_config(tmp_path: Path) -> None:
    """The ecosystem and output lists offer exactly the values the server accepts."""
    options = page(tmp_path).options
    assert [value for value, _ in options["ecosystem"]] == list(ECOSYSTEMS)
    assert [value for value, _ in options["output"]] == list(OUTPUT_FORMATS)


def test_fields_start_at_the_defaults(tmp_path: Path) -> None:
    """Without a config file the fields show the code defaults."""
    fields = page(tmp_path)
    defaults = AnalysisConfig()
    for name in ("include_dev", "include_tests", "analyze_imports"):
        assert ("checked" in fields.fields[name]) is getattr(defaults, name)
    assert fields.fields["max_source_files"]["value"] == str(defaults.max_source_files)
    assert fields.fields["max_file_size_mb"]["value"] == str(defaults.max_file_size_mb)
    assert fields.fields["subfolder"]["value"] == ""
    assert ("auto", True) in fields.options["ecosystem"]
    assert ("both", True) in fields.options["output"]


def test_fields_start_at_the_config_file_values(tmp_path: Path) -> None:
    """A YAML config file changes the starting values (defaults < YAML < the page)."""
    fields = page(
        tmp_path,
        "include_dev: false\necosystem: node\noutput: json\nmax_source_files: 42\n"
        "subfolder: backend\n",
    )
    assert "checked" not in fields.fields["include_dev"]
    assert ("node", True) in fields.options["ecosystem"]
    assert ("json", True) in fields.options["output"]
    assert fields.fields["max_source_files"]["value"] == "42"
    assert fields.fields["subfolder"]["value"] == "backend"


def test_broken_config_file_still_shows_the_page(tmp_path: Path) -> None:
    """A broken YAML file falls back to the defaults on the page (Analyze then shows the error)."""
    fields = page(tmp_path, "max_source_files: [not, a, number\n")
    assert fields.fields["max_source_files"]["value"] == str(AnalysisConfig().max_source_files)


def test_number_limits_match_the_server_checks(tmp_path: Path) -> None:
    """The browser's own number limits are the ones config.validate uses."""
    fields = page(tmp_path).fields
    assert (fields["max_source_files"]["min"], fields["max_source_files"]["max"]) == ("1", "5000")
    assert (fields["max_file_size_mb"]["min"], fields["max_file_size_mb"]["max"]) == ("0.001", "20")


def test_page_has_every_result_section(tmp_path: Path) -> None:
    """Summary, limitations, dependency table, observations and both graphs (spec 5.1)."""
    ids = page(tmp_path).ids
    for element_id in RESULT_IDS:
        assert element_id in ids


def test_page_loads_the_graph_scripts(tmp_path: Path) -> None:
    """vis-network, the shared graph script, the chart script and the page script, in that
    order, all local."""
    assert page(tmp_path).scripts == [
        "/static/vendor/vis-network.min.js",
        "/static/graphs.js",
        "/static/charts.js",
        "/static/app.js",
    ]


def test_page_uses_local_styles_in_dark_theme(tmp_path: Path) -> None:
    """Pico CSS from static/vendor (no CDN), then our style.css; dark theme."""
    fields = page(tmp_path)
    assert fields.stylesheets == ["/static/vendor/pico.min.css", "/static/style.css"]
    assert fields.theme == "dark"


def test_tabs_point_to_their_panels(tmp_path: Path) -> None:
    """Five tabs with ARIA roles; each controls an existing panel labelled by it; only the
    first is selected and in the Tab-key order."""
    fields = page(tmp_path)
    tabs = fields.roles["tab"]
    assert [tab["id"] for tab in tabs] == [f"tab-{name}" for name in TABS]
    assert [tab["aria-selected"] for tab in tabs] == ["true", "false", "false", "false", "false"]
    assert [tab.get("tabindex") for tab in tabs] == [None, "-1", "-1", "-1", "-1"]
    panels = {panel["id"]: panel for panel in fields.roles["tabpanel"]}
    for tab in tabs:
        panel = panels[tab["aria-controls"] or ""]
        assert panel["aria-labelledby"] == tab["id"]
    assert ["hidden" in panel for panel in panels.values()] == [False, True, True, True, True]
    assert len(fields.roles["tablist"]) == 1


@pytest.mark.parametrize(
    "path",
    [
        "/static/vendor/vis-network.min.js",
        "/static/graphs.js",
        "/static/charts.js",
        "/static/vendor/pico.min.css",
    ],
)
def test_scripts_are_served(tmp_path: Path, path: str) -> None:
    """The scripts are served by the app itself (no internet needed)."""
    app = create_app(output_root=tmp_path, config_file_finder=lambda: None)
    client: FlaskClient = app.test_client()
    assert client.get(path).status_code == 200


def test_page_settings_reach_the_script(tmp_path: Path) -> None:
    """The dark-theme colours, the status shapes and the big-graph limit are written into the
    page for app.js (the light report keeps its own colours)."""
    app = create_app(output_root=tmp_path, config_file_finder=lambda: None)
    html = app.test_client().get("/").get_data(as_text=True)
    assert "const PAGE = {" in html
    assert f'"bigGraphNodes": {BIG_GRAPH_NODES}' in html
    assert '"Declared and observed": "#0aac23"' in html
    assert '"Conflicting declaration": "star"' in html
    assert '"#2e7d32"' not in html
    from analyzer.output.palette import STATUS_COLORS

    order = ", ".join(f'"{status}"' for status in STATUS_COLORS)
    assert f'"statusOrder": [{order}]' in html, "legend order reaches the script as a list"


def test_options_from_the_page_are_accepted(tmp_path: Path) -> None:
    """Exactly what app.js sends for the starting values is a valid request."""
    app = create_app(
        client_factory=lambda: FakeGitHubClient(BASIC_REPO),
        output_root=tmp_path,
        config_file_finder=lambda: None,
    )
    options = {
        "include_dev": False,
        "include_tests": True,
        "analyze_imports": True,
        "ecosystem": "auto",
        "output": "json",
        "max_source_files": 500,
        "max_file_size_mb": 1,
        "subfolder": "",
    }
    response = app.test_client().post("/api/analyze", json={"url": URL, "options": options})
    assert response.status_code == 200
    data = response.get_json()
    assert data["config"]["include_dev"] is False
    assert data["run"]["files"] == ["analysis.json"]


def test_vendored_styles_load_nothing_from_the_internet() -> None:
    """pico.min.css has no @import and only inline data: URLs, so the page works offline."""
    css = (Path(__file__).resolve().parents[1] / "static" / "vendor" / "pico.min.css").read_text(
        encoding="utf-8"
    )
    assert "@import" not in css
    urls = re.findall(r"url\(([^)]*)\)", css)
    assert urls and all(url.strip("\"'").startswith("data:") for url in urls)


def test_every_info_button_opens_its_own_hidden_help_text(tmp_path: Path) -> None:
    """Each ⓘ button names one help text, starts closed and has a spoken name; every help
    text has exactly one button and starts hidden (M14 step 2)."""
    fields = page(tmp_path)
    targets = [button["aria-controls"] for button in fields.info_buttons]
    assert sorted(targets) == sorted(f"help-{key}" for key in HELP_KEYS)
    assert set(fields.help_texts) == set(targets)
    assert all(fields.help_texts.values()), "every help text starts hidden"
    for button in fields.info_buttons:
        assert button["type"] == "button", "an info button must never submit the form"
        assert button["aria-expanded"] == "false"
        assert (button["aria-label"] or "").startswith("About ")


def test_every_non_switch_option_has_its_own_label(tmp_path: Path) -> None:
    """Fields outside a wrapping label are tied to one with for=id, so the label (not the
    info button next to it) names the field and app.js can quote it in an error."""
    fields = page(tmp_path)
    for name, attributes in fields.fields.items():
        if attributes.get("type") == "checkbox":
            continue
        assert attributes.get("id") in fields.label_targets, name


def test_help_texts_are_filled_in(tmp_path: Path) -> None:
    """No help text is empty (a missing key in the template would render nothing)."""
    app = create_app(
        client_factory=lambda: FakeGitHubClient(BASIC_REPO),
        output_root=tmp_path / "output",
        config_file_finder=lambda: None,
    )
    html = app.test_client().get("/").get_data(as_text=True)
    for key in HELP_KEYS:
        match = re.search(rf'<p id="help-{key}" class="help" hidden>([^<]*)</p>', html)
        assert match and len(match.group(1).strip()) > 20, key


SCRIPT = Path(__file__).parent.parent / "static" / "app.js"


def script_keys(table_name: str) -> set[str]:
    """The keys of a `const NAME = { key: ... }` table in app.js."""
    text = SCRIPT.read_text(encoding="utf-8")
    block = text.split(f"const {table_name} = {{", 1)[1].split("\n};", 1)[0]
    return set(re.findall(r"^\s*(\w+):", block, re.MULTILINE))


def test_table_columns_can_be_sorted(tmp_path: Path) -> None:
    """Every column but Evidence has a sort button the script knows; none starts sorted."""
    fields = page(tmp_path)
    assert fields.sort_keys == [
        "project",
        "name",
        "version",
        "certainty",
        "status",
        "confidence",
        "purpose",
    ]
    assert set(fields.sort_keys) == script_keys("SORT_KEYS")
    assert fields.sort_headers == ["none"] * len(fields.sort_keys)


def test_table_filters_match_the_script(tmp_path: Path) -> None:
    """The five filter lists each have a matching rule in app.js, and none of them is sent
    to the server as an option (they have no name)."""
    fields = page(tmp_path)
    assert fields.filter_keys == ["project", "ecosystem", "status", "confidence", "certainty"]
    assert set(fields.filter_keys) == script_keys("FILTER_VALUES")
    assert (
        "dep-search" in fields.ids and "clear-filters" in fields.ids and "dep-shown" in fields.ids
    )


def test_status_and_certainty_orders_cover_every_value() -> None:
    """The script's sort orders list every certainty and confidence level the analyzer uses."""
    from analyzer.confidence import HIGH, LOW, MEDIUM

    text = SCRIPT.read_text(encoding="utf-8")
    for value in ("exact", "constrained", "unbounded", "unknown", "conflicting", HIGH, MEDIUM, LOW):
        assert f'"{value}"' in text, value


CHARTS = Path(__file__).parent.parent / "static" / "charts.js"


def test_chart_bars_filter_with_known_filters() -> None:
    """Each chart's bars set a filter app.js knows (so clicking a bar can filter the table)."""
    text = CHARTS.read_text(encoding="utf-8")
    keys = set(re.findall(r'\["chart-\w+", "[^"]+", \w+, "(\w+)"\]', text))
    assert keys == {"status", "confidence", "certainty", "project"}
    assert keys <= script_keys("FILTER_VALUES")


def test_charts_never_insert_html() -> None:
    """Names from the analyzed repository reach the charts; they must go in as text only."""
    text = CHARTS.read_text(encoding="utf-8")
    assert "innerHTML" not in text and "insertAdjacentHTML" not in text


def test_page_has_loading_and_message_parts(tmp_path: Path) -> None:
    """The loading panel (with Cancel) and the message box's action button and code line."""
    ids = page(tmp_path).ids
    for element_id in (
        "loading",
        "loading-title",
        "loading-time",
        "cancel-button",
        "message-action",
        "message-code",
    ):
        assert element_id in ids, element_id
    assert "spinner" not in ids, "the old spinner line was replaced by the loading panel"


def test_every_server_error_has_a_title() -> None:
    """Every error the server can send (each AnalyzerError subclass and the generic one) has a
    plain title and a known action on the page."""
    import analyzer.errors as errors
    from app import GENERIC_ERROR

    codes = {
        cls.__name__
        for cls in vars(errors).values()
        if isinstance(cls, type)
        and issubclass(cls, errors.AnalyzerError)
        and cls is not errors.AnalyzerError
    }
    codes.add(GENERIC_ERROR["code"])
    titles = script_keys("ERROR_INFO")
    assert codes <= titles, codes - titles
    text = SCRIPT.read_text(encoding="utf-8")
    actions = set(re.findall(r'action: "(\w+)"', text))
    action_line = re.search(r"const ACTION_TEXT = \{(.*)\};", text)
    assert action_line
    assert actions == set(re.findall(r"(\w+):", action_line.group(1)))
