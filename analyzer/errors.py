"""Fatal errors: each stops the run and becomes {error: {code, message, hint}} + an HTTP status."""


class AnalyzerError(Exception):
    """Base class for every fatal error. Subclasses set the HTTP status and a default hint."""

    http_status = 500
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
        return {"code": self.code, "message": self.message, "hint": self.hint}


class InvalidURL(AnalyzerError):
    """The text is not a usable link to a GitHub repository."""

    http_status = 400
    default_hint = "Use a link like https://github.com/owner/repo"


class RepoNotFoundOrPrivate(AnalyzerError):
    """GitHub says the repository does not exist, or it is private."""

    http_status = 404
    default_hint = "Check the spelling. Only public repositories can be analyzed."


class GitHubAPIError(AnalyzerError):
    """GitHub could not be reached or returned an unexpected answer."""

    http_status = 502
    default_hint = (
        "GitHub may be busy or the rate limit may be reached. Try again in a few minutes."
    )
