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
