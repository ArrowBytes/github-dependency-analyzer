"""Flask web app: a thin wrapper that passes the URL to the engine and returns its JSON."""

import logging
from collections.abc import Callable
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request

from analyzer.config import build_config, find_config_file
from analyzer.errors import AnalyzerError
from analyzer.github_client import GitHubClient
from analyzer.output.json_writer import result_to_dict, write_json
from analyzer.pipeline import analyze

OUTPUT_ROOT = Path(__file__).resolve().parent / "output"
GENERIC_ERROR = {
    "code": "InternalError",
    "severity": "error",
    "message": "Something went wrong, see the server log.",
    "hint": "This is a bug in the analyzer, not a problem with the repository URL.",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def create_app(
    client_factory: Callable[[], GitHubClient] = GitHubClient.from_env,
    output_root: Path = OUTPUT_ROOT,
    config_file_finder: Callable[[], Path | None] = find_config_file,
) -> Flask:
    """Build the Flask app. Tests pass a fake client, a temporary output folder and no YAML file."""
    app = Flask(__name__)

    @app.get("/")
    def index() -> str:
        """Serve the single page."""
        return render_template("index.html")

    @app.post("/api/analyze")
    def api_analyze() -> tuple[Response, int]:
        """Run one analysis for {"url": ..., "options": {...}}; return result JSON or error JSON."""
        url, options = read_request_body()
        try:
            config = build_config(config_file_finder(), options)
            result = analyze(url, config, client_factory())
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


def read_request_body() -> tuple[str, object]:
    """Read 'url' and 'options' from the JSON body; a missing or odd url becomes ''.

    options is returned as-is (or None); build_config checks it and raises InvalidConfig.
    """
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return "", None
    url = body.get("url")
    return (url if isinstance(url, str) else ""), body.get("options")


app = create_app()
