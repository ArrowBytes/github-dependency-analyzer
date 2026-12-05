"""Every import form the scanner knows (a test fixture; never run)."""
import os
import os.path, json as j
import google.cloud.storage
from collections import abc
from xml.etree import ElementTree as ET
from . import sibling
from ..pkg import thing
from .models import Model
import typing
from typing import TYPE_CHECKING

try:
    import ujson
except (ValueError, ImportError):
    from simplejson import loads
else:
    import after_try
finally:
    import in_finally

try:
    import must_have
except Exception:
    pass

try:
    import anything
except:
    pass

if TYPE_CHECKING:
    from numpy import ndarray
else:
    import pandas

if typing.TYPE_CHECKING:
    import scipy


def plugins(name):
    import importlib
    from importlib import import_module

    importlib.import_module("yaml")
    import_module("toml.decoder")
    __import__("requests")
    importlib.import_module(".local", package="x")
    importlib.import_module(name)
    __import__(f"plugin_{name}")
    return importlib.import_module()


x = "import notanimport"
