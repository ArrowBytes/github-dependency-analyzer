"""Fatal errors: each stops the run and becomes {error: {code, message, hint}} + an HTTP status."""


class AnalyzerError(Exception):
    """Base class for every fatal error. Subclasses set HTTP status, severity and default hint."""

    http_status = 500
    severity = "error"
    default_hint = ""

    def __init__(self, message: str, hint: str | None = None) -> None:
        """Store a human-readable message and an optional hint on how to fix it."""
        super().__init__(message)
        self.message = message
        self.hint = hint if hint is not None else self.default_hint

    @property
    def code(self) -> str:
        """The error code is simply the class name, e.g. 'InvalidURL'."""
        return type(self).__name__

    def to_dict(self) -> dict[str, str]:
        """The error as the JSON-ready dict the web page shows."""
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "hint": self.hint,
        }


class InvalidURL(AnalyzerError):
    """The text is not a usable link to a GitHub repository."""

    http_status = 400
    default_hint = "Use a link like https://github.com/owner/repo"


class InvalidConfig(AnalyzerError):
    """A setting (from the YAML file or the request) has a wrong name, type or value."""

    http_status = 400
    default_hint = "See config/default.yaml for every option and its allowed values."


class RepoNotFoundOrPrivate(AnalyzerError):
    """GitHub says the repository does not exist, or it is private."""

    http_status = 404
    default_hint = "Check the spelling. Only public repositories can be analyzed."


class EmptyRepo(AnalyzerError):
    """The repository exists but has no commits, so there is nothing to analyze."""

    http_status = 404
    default_hint = "Push at least one commit, or choose another repository."


class AccessBlocked(AnalyzerError):
    """GitHub refuses access for a reason other than the rate limit (e.g. legal block)."""

    http_status = 403
    default_hint = "GitHub does not allow this repository to be read. Choose another repository."


class RateLimit(AnalyzerError):
    """GitHub's hourly API limit is (nearly) used up. Temporary, so it is shown as a warning."""

    http_status = 429
    severity = "warning"
    default_hint = "Wait until the reset time and try again."


class GitHubAPIError(AnalyzerError):
    """GitHub could not be reached or returned an unexpected answer (after retries)."""

    http_status = 502
    default_hint = (
        "GitHub may be busy or the rate limit may be reached. Try again in a few minutes."
    )


class UnsupportedRepo(AnalyzerError):
    """The repository contains no Python or Node.js project (raised from M3, after discovery)."""

    http_status = 422
    default_hint = "Only Python and Node.js / JavaScript projects are supported."
