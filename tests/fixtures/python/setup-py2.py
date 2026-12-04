# Fixture: Python 2 code (a syntax error for Python 3's ast)
from distutils.core import setup
print "installing"
setup(name="old", install_requires=["six"])
