# Fixture: an old-style setup.py sub-project (read with ast, never run)
from setuptools import setup

setup(
    name="legacy",
    install_requires=["six>=1.16"],
    tests_require=["nose"],
)
