"""Flask web app: a thin wrapper that passes the URL to the engine and returns its JSON."""

import logging
import re
from collections.abc import Callable
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory

from analyzer.config import AnalysisConfig, build_config, find_config_file
from analyzer.errors import AnalyzerError
from analyzer.github_client import GitHubClient
from analyzer.output.html_report import BIG_GRAPH_NODES, graph_colors
from analyzer.output.json_writer import result_to_dict
from analyzer.output.palette import STATUS_COLORS
from analyzer.output.run_folder import save_run
from analyzer.pipeline import analyze
from analyzer.reconcile import NOTE_NOT_PROOF

OUTPUT_ROOT = Path(__file__).resolve().parent / "output"
# The download route serves only these names, so a crafted path ('../.env') can't reach any
# other file: a run id is a folder name, a file is analysis.json, report.html or an image.
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
DOWNLOAD_PATTERN = re.compile(r"analysis\.json|report\.html|graphs/[a-z0-9_]+\.(png|svg)")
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
        """Serve the single page, its Advanced options filled in from the config file."""
        return render_template(
            "index.html",
            config=page_config(config_file_finder()),
            page_settings={
                "colors": graph_colors("dark"),
                # The legend order as a list: tojson sorts dict keys A-Z, so the page can't
                # take the order from the colours' keys.
                "statusOrder": list(STATUS_COLORS),
                "bigGraphNodes": BIG_GRAPH_NODES,
                "notProof": NOTE_NOT_PROOF,
            },
        )

    @app.post("/api/analyze")
    def api_analyze() -> tuple[Response, int]:
        """Run one analysis for {"url": ..., "options": {...}}; return result JSON or error JSON."""
        url, options = read_request_body()
        try:
            config = build_config(config_file_finder(), options)
            result = analyze(url, config, client_factory())
            saved = save_run(result, output_root)
        except AnalyzerError as error:
            logger.info("Analysis of %r failed: %s %s", url, error.code, error.message)
            return jsonify({"error": error.to_dict()}), error.http_status
        except Exception:
            logger.exception("Unexpected error while analyzing %r", url)
            return jsonify({"error": GENERIC_ERROR}), 500
        logger.info("Saved %s: %s", saved.folder, ", ".join(saved.files))
        data = result_to_dict(result)
        data["run"] = {"id": saved.run_id, "files": saved.files}
        return jsonify(data), 200

    @app.get("/download/<run_id>/<path:file_name>")
    def download(run_id: str, file_name: str) -> Response:
        """Send one saved file of a run as a download; anything else is 404 Not Found."""
        if not RUN_ID_PATTERN.fullmatch(run_id) or not DOWNLOAD_PATTERN.fullmatch(file_name):
            abort(404)
        return send_from_directory(output_root / run_id, file_name, as_attachment=True)

    return app


def page_config(yaml_path: Path | None) -> AnalysisConfig:
    """The settings the Advanced options start with: defaults < YAML file.

    A broken YAML file falls back to the defaults here, so the page still opens; pressing
    Analyze then shows the file's InvalidConfig error.
    """
    try:
        return build_config(yaml_path)
    except AnalyzerError:
        return AnalysisConfig()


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
