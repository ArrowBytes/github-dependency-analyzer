"""Makes every spelling of a package name the same (M1: Python names only; widened in M8)."""

import re


def normalize_python_name(name: str) -> str:
    """Normalize a Python package name (PEP 503): lowercase; runs of '-', '_', '.' become '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()
