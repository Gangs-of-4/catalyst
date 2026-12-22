"""Vercel entrypoint (issue #71). Vercel looks for a top-level `app` here; the app itself is the
package `src`, which uses relative imports, so it is imported as `src.main`."""

from src.main import app

__all__ = ["app"]
