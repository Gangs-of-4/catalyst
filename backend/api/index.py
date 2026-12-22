"""Vercel entrypoint (issue #71). Vercel's Python runtime serves files under api/; every path is
rewritten here (vercel.json). The app is the package `src`, which uses relative imports, so the
backend folder goes on the path and the app is imported as `src.main`."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.main import app  # noqa: E402

__all__ = ["app"]
