"""Makes every spelling of a package name the same (Python and npm names; widened in M8)."""

import re


def normalize_python_name(name: str) -> str:
    """Normalize a Python package name (PEP 503): lowercase; runs of '-', '_', '.' become '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_npm_name(name: str) -> str:
    """Normalize an npm package name: lowercase, '@scope/' kept ('@Babel/Core' → '@babel/core')."""
    return name.strip().lower()


def normalize_name(name: str, ecosystem: str) -> str:
    """Normalize a name with the rule of its ecosystem ('python' or 'node')."""
    if ecosystem == "node":
        return normalize_npm_name(name)
    return normalize_python_name(name)
