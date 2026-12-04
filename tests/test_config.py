"""Tests for AnalysisConfig: precedence (defaults < YAML < options) and validation."""

from pathlib import Path
from typing import Any

import pytest

from analyzer import config
from analyzer.config import DEFAULT_CONFIG_FILE, AnalysisConfig, build_config, find_config_file
from analyzer.errors import InvalidConfig


def write_yaml(tmp_path: Path, text: str) -> Path:
    """Write a YAML config file in tmp_path and return its path."""
    path = tmp_path / "test.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_match_the_spec() -> None:
    """With nothing given, every setting has the spec's default."""
    settings = build_config()
    assert settings == AnalysisConfig()
    assert (settings.max_source_files, settings.max_file_bytes) == (500, 1024 * 1024)
    assert settings.max_manifest_bytes == 20 * 1024 * 1024
    assert "node_modules" in settings.ignored_dirs


def test_default_yaml_file_matches_the_built_in_defaults() -> None:
    """config/default.yaml must stay in step with the defaults in the code."""
    assert build_config(DEFAULT_CONFIG_FILE) == AnalysisConfig()


def test_yaml_overrides_defaults_and_options_override_yaml(tmp_path: Path) -> None:
    """Precedence: defaults < YAML file < request options."""
    yaml_path = write_yaml(tmp_path, "ecosystem: python\ninclude_dev: false\n")
    settings = build_config(yaml_path, {"include_dev": True})
    assert settings.ecosystem == "python"  # from YAML
    assert settings.include_dev is True  # options beat YAML
    assert settings.output == "both"  # untouched default


def test_empty_yaml_file_means_defaults(tmp_path: Path) -> None:
    """An empty (or comments-only) YAML file changes nothing."""
    assert build_config(write_yaml(tmp_path, "# nothing\n")) == AnalysisConfig()


@pytest.mark.parametrize(
    ("options", "fragment"),
    [
        ({"colour": "blue"}, "Unknown option"),
        ({"include_dev": "yes"}, "true or false"),
        ({"ecosystem": "go"}, "auto, python, node"),
        ({"output": "pdf"}, "both, json, report"),
        ({"max_source_files": 0}, "from 1 to 5000"),
        ({"max_source_files": 5001}, "from 1 to 5000"),
        ({"max_source_files": 10.5}, "whole number"),
        ({"max_source_files": True}, "whole number"),
        ({"max_file_size_mb": 0}, "from 0.001 to 20"),
        ({"max_file_size_mb": "1MB"}, "a number"),
        ({"max_manifest_size_mb": 101}, "from 0.001 to 100"),
        ({"ignored_dirs": "node_modules"}, "list"),
        ({"subfolder": "../secrets"}, "'..'"),
        ({"subfolder": 3}, "text"),
    ],
)
def test_bad_options_raise_invalid_config(options: dict[str, Any], fragment: str) -> None:
    """Each wrong name, type or range gives InvalidConfig with a helpful message."""
    with pytest.raises(InvalidConfig) as caught:
        build_config(options=options)
    assert fragment in caught.value.message
    assert caught.value.http_status == 400


def test_options_must_be_a_mapping() -> None:
    """Options that aren't 'name: value' pairs are rejected."""
    with pytest.raises(InvalidConfig, match="name: value"):
        build_config(options=["include_dev"])


def test_floats_allowed_for_sizes_and_subfolder_is_cleaned() -> None:
    """Sizes may be fractions of a MB; '/backend/' becomes 'backend'."""
    settings = build_config(options={"max_file_size_mb": 0.5, "subfolder": " /backend/ "})
    assert settings.max_file_bytes == 512 * 1024
    assert settings.subfolder == "backend"


@pytest.mark.parametrize(
    ("text", "fragment"),
    [("ecosystem: [unclosed", "not valid YAML"), ("- just\n- a list\n", "name: value")],
)
def test_broken_yaml_files_raise_invalid_config(tmp_path: Path, text: str, fragment: str) -> None:
    """Invalid YAML, or YAML that isn't a set of options, is reported clearly."""
    with pytest.raises(InvalidConfig, match=fragment):
        build_config(write_yaml(tmp_path, text))


def test_missing_yaml_file_raises_invalid_config(tmp_path: Path) -> None:
    """Naming a config file that doesn't exist is an error, not silently ignored."""
    with pytest.raises(InvalidConfig, match="not found"):
        build_config(tmp_path / "nope.yaml")


def test_find_config_file_uses_env_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ANALYZER_CONFIG in .env picks the file (relative to the project folder)."""
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setenv("ANALYZER_CONFIG", "config/python-only.yaml")
    assert find_config_file() == config.PROJECT_ROOT / "config" / "python-only.yaml"


def test_find_config_file_defaults_to_default_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ANALYZER_CONFIG, config/default.yaml is used."""
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.delenv("ANALYZER_CONFIG", raising=False)
    assert find_config_file() == DEFAULT_CONFIG_FILE
