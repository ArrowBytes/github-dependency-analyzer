"""Tests for the Flask app, using Flask's test client and the offline FakeGitHubClient."""

from pathlib import Path

from fake_github import FIXTURE_REPOS, FakeGitHubClient
from flask.testing import FlaskClient

from app import create_app


def make_client(tmp_path: Path, github: object) -> FlaskClient:
    """A Flask test client whose engine uses `github` and writes output into tmp_path."""
    app = create_app(client_factory=lambda: github, output_root=tmp_path)
    return app.test_client()


def fake_github() -> FakeGitHubClient:
    """The python_basic fixture repo served as octo/demo."""
    return FakeGitHubClient(FIXTURE_REPOS / "python_basic")


class ExplodingClient:
    """A broken client, to check unexpected errors are hidden from the user."""

    def get_repo(self, owner: str, repo: str) -> None:
        """Fail with an internal detail that must not reach the browser."""
        raise RuntimeError("secret internal detail")


def test_index_page_is_served(tmp_path: Path) -> None:
    """GET / returns the page with the URL box."""
    response = make_client(tmp_path, fake_github()).get("/")
    assert response.status_code == 200
    assert b'id="repo-url"' in response.data


def test_analyze_returns_result_and_saves_json(tmp_path: Path) -> None:
    """A valid URL returns the result JSON and saves analysis.json in a run folder."""
    response = make_client(tmp_path, fake_github()).post(
        "/api/analyze", json={"url": "https://github.com/octo/demo"}
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data["snapshot"]["stamp"].startswith("Analysis of octo/demo")
    assert [d["name"] for d in data["dependencies"]] == [
        "flask",
        "python-dotenv",
        "pyyaml",
        "requests",
    ]
    assert len(list(tmp_path.glob("*/analysis.json"))) == 1


def test_invalid_url_returns_400_error_json(tmp_path: Path) -> None:
    """An invalid URL returns HTTP 400 with code, message and hint."""
    response = make_client(tmp_path, fake_github()).post(
        "/api/analyze", json={"url": "https://gitlab.com/a/b"}
    )
    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "InvalidURL"
    assert error["message"] and error["hint"]


def test_missing_body_returns_400(tmp_path: Path) -> None:
    """A request without a JSON body is treated as an empty URL."""
    response = make_client(tmp_path, fake_github()).post("/api/analyze", data="nonsense")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "InvalidURL"


def test_unknown_repo_returns_404(tmp_path: Path) -> None:
    """A repo that doesn't exist returns HTTP 404 and nothing is saved."""
    response = make_client(tmp_path, fake_github()).post(
        "/api/analyze", json={"url": "https://github.com/octo/missing"}
    )
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "RepoNotFoundOrPrivate"
    assert list(tmp_path.iterdir()) == []


def test_unexpected_error_returns_generic_500(tmp_path: Path) -> None:
    """An unexpected crash returns a generic message; internal details are not shown."""
    response = make_client(tmp_path, ExplodingClient()).post(
        "/api/analyze", json={"url": "https://github.com/octo/demo"}
    )
    assert response.status_code == 500
    assert response.get_json()["error"]["code"] == "InternalError"
    assert b"secret internal detail" not in response.data
