"""Makes every spelling of a name the same: Python and npm packages, container images.

M8 widens these rules."""

import re


def normalize_python_name(name: str) -> str:
    """Normalize a Python package name (PEP 503): lowercase; runs of '-', '_', '.' become '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_npm_name(name: str) -> str:
    """Normalize an npm package name: lowercase, '@scope/' kept ('@Babel/Core' → '@babel/core')."""
    return name.strip().lower()


DOCKER_HUB_PREFIXES = ("docker.io/", "index.docker.io/", "registry-1.docker.io/")


def normalize_image_name(name: str) -> str:
    """Normalize a container image name: lowercase; Docker Hub's 'docker.io/' and 'library/'
    removed ('docker.io/library/Postgres' → 'postgres'); other registries kept ('ghcr.io/o/app').
    """
    name = name.strip().lower()
    for prefix in DOCKER_HUB_PREFIXES:
        name = name.removeprefix(prefix)
    return name.removeprefix("library/")


def normalize_name(name: str, ecosystem: str) -> str:
    """Normalize a name with the rule of its ecosystem ('python', 'node' or 'docker')."""
    if ecosystem == "node":
        return normalize_npm_name(name)
    if ecosystem == "docker":
        return normalize_image_name(name)
    return normalize_python_name(name)
