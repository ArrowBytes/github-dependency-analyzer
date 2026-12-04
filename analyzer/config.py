"""All analysis settings in one place. Precedence: defaults < YAML config file < request options."""

import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from analyzer.errors import InvalidConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config" / "default.yaml"
CONFIG_ENV_VAR = "ANALYZER_CONFIG"
BYTES_PER_MB = 1024 * 1024

ECOSYSTEMS = ("auto", "python", "node")
OUTPUT_FORMATS = ("both", "json", "report")
DEFAULT_IGNORED_DIRS = [
    "node_modules", ".git", "venv", ".venv", "env", "dist", "build", "__pycache__",
    "site-packages", "vendor", ".tox", ".next", "coverage",
]  # fmt: skip


@dataclass
class AnalysisConfig:
    """Every setting with its default. Most settings take effect in the milestone that uses them."""

    include_dev: bool = True
    include_tests: bool = True
    analyze_imports: bool = True
    ecosystem: str = "auto"
    output: str = "both"
    max_source_files: int = 500
    max_file_size_mb: float = 1
    max_manifest_size_mb: float = 20
    subfolder: str = ""
    ignored_dirs: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_DIRS))

    @property
    def max_file_bytes(self) -> int:
        """The source-file size cap in bytes."""
        return int(self.max_file_size_mb * BYTES_PER_MB)

    @property
    def max_manifest_bytes(self) -> int:
        """The manifest/lockfile size cap in bytes."""
        return int(self.max_manifest_size_mb * BYTES_PER_MB)


OPTION_NAMES = [option.name for option in fields(AnalysisConfig)]


def build_config(yaml_path: Path | None = None, options: Any = None) -> AnalysisConfig:
    """Combine defaults < YAML file < request options into one validated AnalysisConfig."""
    values = asdict(AnalysisConfig())
    if yaml_path is not None:
        values.update(read_yaml_options(yaml_path))
    if options is not None:
        values.update(require_mapping(options, "The request's options"))
    return validate(values)


def find_config_file() -> Path | None:
    """The YAML file to use: ANALYZER_CONFIG from .env, else config/default.yaml if present."""
    load_dotenv(ENV_FILE)
    chosen = os.getenv(CONFIG_ENV_VAR)
    if chosen:
        return PROJECT_ROOT / chosen
    return DEFAULT_CONFIG_FILE if DEFAULT_CONFIG_FILE.is_file() else None


def read_yaml_options(path: Path) -> dict[str, Any]:
    """Read a YAML config file safely (no code is ever run) and return its options."""
    if not path.is_file():
        raise InvalidConfig(f"Config file '{path.name}' was not found.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise InvalidConfig(f"Config file '{path.name}' is not valid YAML: {error}") from error
    if data is None:
        return {}
    return require_mapping(data, f"Config file '{path.name}'")


def require_mapping(data: Any, source: str) -> dict[str, Any]:
    """Raise InvalidConfig unless data is a mapping of option names to values."""
    if not isinstance(data, dict):
        raise InvalidConfig(f"{source} must be a set of 'name: value' options.")
    return data


def validate(values: dict[str, Any]) -> AnalysisConfig:
    """Check every option's name, type and range; return AnalysisConfig or raise InvalidConfig."""
    unknown = sorted(set(values) - set(OPTION_NAMES))
    if unknown:
        raise InvalidConfig(
            f"Unknown option(s): {', '.join(map(str, unknown))}.",
            hint=f"Valid options are: {', '.join(OPTION_NAMES)}.",
        )
    for name in ("include_dev", "include_tests", "analyze_imports"):
        require_bool(name, values[name])
    require_choice("ecosystem", values["ecosystem"], ECOSYSTEMS)
    require_choice("output", values["output"], OUTPUT_FORMATS)
    require_number("max_source_files", values["max_source_files"], 1, 5000, whole=True)
    require_number("max_file_size_mb", values["max_file_size_mb"], 0.001, 20)
    require_number("max_manifest_size_mb", values["max_manifest_size_mb"], 0.001, 100)
    require_string_list("ignored_dirs", values["ignored_dirs"])
    values["subfolder"] = clean_subfolder(values["subfolder"])
    return AnalysisConfig(**values)


def require_bool(name: str, value: Any) -> None:
    """The value must be true or false."""
    if not isinstance(value, bool):
        raise InvalidConfig(f"Option '{name}' must be true or false, not {value!r}.")


def require_choice(name: str, value: Any, choices: tuple[str, ...]) -> None:
    """The value must be one of the allowed words."""
    if value not in choices:
        raise InvalidConfig(f"Option '{name}' must be one of {', '.join(choices)}, not {value!r}.")


def require_number(
    name: str, value: Any, minimum: float, maximum: float, whole: bool = False
) -> None:
    """The value must be a number (a whole one if whole=True) from minimum to maximum.

    bool is rejected on purpose: in Python, True and False also count as the numbers 1 and 0.
    """
    allowed_types = (int,) if whole else (int, float)
    if isinstance(value, bool) or not isinstance(value, allowed_types):
        kind = "a whole number" if whole else "a number"
        raise InvalidConfig(f"Option '{name}' must be {kind}, not {value!r}.")
    if not minimum <= value <= maximum:
        raise InvalidConfig(f"Option '{name}' must be from {minimum} to {maximum}, not {value}.")


def require_string_list(name: str, value: Any) -> None:
    """The value must be a list of text items."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidConfig(f"Option '{name}' must be a list of folder names.")


def clean_subfolder(value: Any) -> str:
    """Normalize 'backend/' or '/backend' to 'backend'; reject non-text and '..' parts."""
    if not isinstance(value, str):
        raise InvalidConfig(f"Option 'subfolder' must be text, not {value!r}.")
    cleaned = value.strip().strip("/")
    if ".." in cleaned.split("/"):
        raise InvalidConfig("Option 'subfolder' must not contain '..'.")
    return cleaned
