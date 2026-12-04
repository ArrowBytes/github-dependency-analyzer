# Fixture: setup.py read with ast only (never run). Literal values, variables and list + list.
from setuptools import find_packages, setup

BASE = [
    "requests>=2.31",
    "click==8.1.7",
]
EXTRA_DOCS: list[str] = ["sphinx>=7"]
VERSION = get_version()  # computed: ignored, and not used for dependencies

setup(
    name="setup-demo",
    version=VERSION,
    packages=find_packages(),
    install_requires=BASE + ["rich"],
    extras_require={
        "docs": EXTRA_DOCS,
        "test": ["pytest>=8"],
        "socks": "pysocks\nwin-inet-pton; sys_platform == 'win32'",
    },
    tests_require=("pytest-cov",),
    setup_requires=["setuptools_scm"],
)
