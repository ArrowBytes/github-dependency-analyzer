# Fixture: dependencies computed at run time, so they can't be read
import setuptools

with open("requirements.txt") as handle:
    REQUIREMENTS = handle.read().splitlines()

setuptools.setup(
    name="computed-demo",
    install_requires=REQUIREMENTS,
    extras_require=get_extras(),
    tests_require=["pytest"],
)
