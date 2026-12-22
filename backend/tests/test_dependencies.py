"""requirements.txt and pyproject.toml list the same runtime dependencies.

CI installs from requirements.txt. The Vercel build installs from pyproject.toml (issue #71). If
the two lists drift apart, the deployed app runs with different packages than the ones CI tested.
"""

import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def requirements() -> list[str]:
    lines = (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith(("#", "-"))]


def test_pyproject_dependencies_match_requirements():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert sorted(project["dependencies"]) == sorted(requirements())


def test_every_requirement_is_pinned():
    assert all("==" in req for req in requirements())
