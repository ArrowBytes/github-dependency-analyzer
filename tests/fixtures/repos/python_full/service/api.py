"""Fixture source file: read as text for its imports, never run."""
from typing import TYPE_CHECKING

import fastapi

try:
    import ujson as json
except ImportError:
    import json

if TYPE_CHECKING:
    from httpx import Client

from . import settings

app = fastapi.FastAPI()
