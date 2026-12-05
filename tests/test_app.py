"""Tests for the Flask app, using Flask's test client and the offline FakeGitHubClient."""

from pathlib import Path
from typing import Any

import pytest
from fake_github import FIXTURE_REPOS, FakeGitHubClient
from flask.testing import FlaskClient

from app import create_app

BASIC_REPO = FIXTURE_REPOS / "python_basic"
URL = "https://github.com/octo/demo"


def make_client(tmp_path: Path, github: object) -> FlaskClient:
    """A Flask test client: engine uses `github`, writes into tmp_path, reads no YAML file."""
    app = create_app(
        client_factory=lambda: github, output_root=tmp_path, config_file_finder=lambda: None
    )
    return app.test_client()


def post(client: FlaskClient, body: Any):
    """POST a JSON body to /api/analyze."""
    return client.post("/api/analyze", json=body)


class ExplodingClient:
    """A broken client, to check unexpected errors are hidden from the user."""

    def check_rate_limit(self) -> None:
        """Fail with an internal detail that must not reach the browser."""
        raise RuntimeError("secret internal detail")


def test_index_page_is_served(tmp_path: Path) -> None:
    """GET / returns the page with the URL box and the (hidden) message box."""
    response = make_client(tmp_path, FakeGitHubClient(BASIC_REPO)).get("/")
    assert response.status_code == 200
    assert b'id="repo-url"' in response.data
    assert b'id="message-box"' in response.data


def test_analyze_returns_result_and_saves_json(tmp_path: Path) -> None:
    """A valid URL returns the result JSON and saves analysis.json in a run folder."""
    response = post(make_client(tmp_path, FakeGitHubClient(BASIC_REPO)), {"url": URL})
    assert response.status_code == 200
    data = response.get_json()
    assert data["snapshot"]["stamp"].startswith("Analysis of octo/demo")
    assert [d["name"] for d in data["dependencies"]] == [
        "flask",
        "pytest",
        "python-dotenv",
        "pyyaml",
        "requests",
    ]
    assert len(list(tmp_path.glob("*/analysis.json"))) == 1


def test_request_options_are_applied(tmp_path: Path) -> None:
    """Options sent with the request end up in the result's config."""
    body = {"url": URL, "options": {"ecosystem": "python", "max_source_files": 50}}
    data = post(make_client(tmp_path, FakeGitHubClient(BASIC_REPO)), body).get_json()
    assert (data["config"]["ecosystem"], data["config"]["max_source_files"]) == ("python", 50)


@pytest.mark.parametrize(
    ("body", "github_options", "status", "code"),
    [
        ({"url": "https://gitlab.com/a/b"}, {}, 400, "InvalidURL"),
        ("nonsense", {}, 400, "InvalidURL"),
        ({"url": URL, "options": {"ecosystem": "go"}}, {}, 400, "InvalidConfig"),
        ({"url": URL, "options": "fast"}, {}, 400, "InvalidConfig"),
        ({"url": "https://github.com/octo/missing"}, {}, 404, "RepoNotFoundOrPrivate"),
        ({"url": URL}, {"private": True}, 404, "RepoNotFoundOrPrivate"),
        ({"url": URL}, {"empty": True}, 404, "EmptyRepo"),
        ({"url": URL}, {"calls_left": 1}, 429, "RateLimit"),
    ],
)
def test_errors_return_status_and_error_json(
    tmp_path: Path, body: Any, github_options: dict[str, Any], status: int, code: str
) -> None:
    """Each fatal error returns its HTTP status and {code, severity, message, hint}."""
    github = FakeGitHubClient(BASIC_REPO, **github_options)
    response = post(make_client(tmp_path, github), body)
    assert response.status_code == status
    error = response.get_json()["error"]
    assert error["code"] == code
    assert error["message"] and error["hint"]
    assert list(tmp_path.iterdir()) == []


def test_preflight_stop_is_a_warning_with_the_reason(tmp_path: Path) -> None:
    """The pre-flight stop is sent as a warning whose message explains why."""
    github = FakeGitHubClient(BASIC_REPO, calls_left=1, has_token=False)
    error = post(make_client(tmp_path, github), {"url": URL}).get_json()["error"]
    assert error["severity"] == "warning"
    assert error["message"].startswith("Stopped before starting: only 1 of 60")
    assert "token" in error["hint"]


def test_unexpected_error_returns_generic_500(tmp_path: Path) -> None:
    """An unexpected crash returns a generic message; internal details are not shown."""
    response = post(make_client(tmp_path, ExplodingClient()), {"url": URL})
    assert response.status_code == 500
    assert response.get_json()["error"]["code"] == "InternalError"
    assert b"secret internal detail" not in response.data


# --- saved files and downloads (spec 5.12) ----------------------------------------------------


def analyzed(tmp_path: Path, options: dict | None = None) -> tuple[FlaskClient, dict]:
    """A client and the JSON of one successful run."""
    client = make_client(tmp_path, FakeGitHubClient(BASIC_REPO))
    body: dict[str, Any] = {"url": URL}
    if options is not None:
        body["options"] = options
    response = post(client, body)
    assert response.status_code == 200
    return client, response.get_json()


def test_response_names_the_run_and_its_files(tmp_path: Path) -> None:
    """The API answer says where the run was saved; the folder holds those files."""
    _, data = analyzed(tmp_path)
    run = data["run"]
    assert run["files"][:2] == ["analysis.json", "report.html"]
    assert "graphs/overview.png" in run["files"]
    assert all((tmp_path / run["id"] / name).is_file() for name in run["files"])


def test_download_saved_files(tmp_path: Path) -> None:
    """Saved files download as attachments with the right content."""
    client, data = analyzed(tmp_path)
    run_id = data["run"]["id"]
    response = client.get(f"/download/{run_id}/analysis.json")
    assert response.status_code == 200
    assert "attachment" in response.headers["Content-Disposition"]
    assert response.get_json()["snapshot"] == data["snapshot"]
    report = client.get(f"/download/{run_id}/report.html")
    assert report.status_code == 200
    assert b"<!doctype html>" in report.data
    assert client.get(f"/download/{run_id}/graphs/overview.svg").status_code == 200


def test_output_option_json_saves_no_report(tmp_path: Path) -> None:
    """With output 'json' only analysis.json exists, so the report can't be downloaded."""
    client, data = analyzed(tmp_path, {"output": "json"})
    assert data["run"]["files"] == ["analysis.json"]
    assert client.get(f"/download/{data['run']['id']}/report.html").status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/download/RUN/../../.env",
        "/download/RUN/..%2F..%2F.env",
        "/download/RUN/graphs/../analysis.json",
        "/download/RUN/notes.txt",
        "/download/RUN/graphs/x.html",
        "/download/../analysis.json",
        "/download/.hidden/analysis.json",
        "/download/no_such_run/analysis.json",
    ],
)
def test_download_refuses_other_paths(tmp_path: Path, path: str) -> None:
    """Crafted, unknown or missing paths are 404, never another file."""
    (tmp_path / ".env").write_text("GITHUB_TOKEN=secret", encoding="utf-8")  # next to output/
    client, data = analyzed(tmp_path / "output")
    response = client.get(path.replace("RUN", data["run"]["id"]))
    assert response.status_code == 404
    assert b"secret" not in response.data


def test_page_has_download_area(tmp_path: Path) -> None:
    """The page has a place for the download links."""
    response = make_client(tmp_path, FakeGitHubClient(BASIC_REPO)).get("/")
    assert b'id="downloads"' in response.data
