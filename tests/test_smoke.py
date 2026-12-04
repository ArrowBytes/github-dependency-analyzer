"""Smoke test: proves the test setup works and the analyzer package can be imported."""

import analyzer


def test_analyzer_package_imports() -> None:
    """The analyzer package can be imported from the tests."""
    assert analyzer.__doc__ is not None
