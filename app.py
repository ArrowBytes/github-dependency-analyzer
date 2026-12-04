"""Flask web app: a thin wrapper that passes the URL to the engine and returns its JSON."""

import logging
from collections.abc import Callable
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request

from analyzer.errors import AnalyzerError
from analyzer.github_client import GitHubClient
from analyzer.output.json_writer import result_to_dict, write_json
from analyzer.pipeline import analyze

OUTPUT_ROOT = Path(__file__).resolve().parent / "output"
GENERIC_ERROR = {
    "code": "InternalError",
    "message": "Something went wrong, see the server log.",
    "hint": "This is a bug in the analyzer, not a problem with the repository URL.",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def create_app(
    client_factory: Callable[[], GitHubClient] = GitHubClient.from_env,
    output_root: Path = OUTPUT_ROOT,
) -> Flask:
    """Build the Flask app. Tests pass a fake client factory and a temporary output folder."""
    app = Flask(__name__)

    @app.get("/")
    def index() -> str:
        """Serve the single page."""
        return render_template("index.html")

    @app.post("/api/analyze")
    def api_analyze() -> tuple[Response, int]:
        """Run one analysis for {"url": ...} and return the result JSON (or an error JSON)."""
        url = url_from_request()
        try:
            result = analyze(url, client_factory())
            saved_to = write_json(result, output_root)
        except AnalyzerError as error:
            logger.info("Analysis of %r failed: %s %s", url, error.code, error.message)
            return jsonify({"error": error.to_dict()}), error.http_status
        except Exception:
            logger.exception("Unexpected error while analyzing %r", url)
            return jsonify({"error": GENERIC_ERROR}), 500
        logger.info("Saved %s", saved_to)
        return jsonify(result_to_dict(result)), 200

    return app


def url_from_request() -> str:
    """Read the 'url' field from the JSON body; anything missing or odd becomes ''."""
    body = request.get_json(silent=True)
    url = body.get("url") if isinstance(body, dict) else None
    return url if isinstance(url, str) else ""


app = create_app()
