"""Install the integration's dependencies in the devcontainer.

Each requirement in manifest.json is installed in editable mode from a
sibling checkout (a folder next to this repository whose pyproject.toml
declares the same project name), so library changes can be tried without a
release. Requirements without a sibling checkout come from PyPI.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "custom_components" / "poolcop" / "manifest.json"


def normalize(name: str) -> str:
    """Return a project name normalized as in PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def sibling_projects() -> dict[str, Path]:
    """Map the project names of sibling checkouts to their folders."""
    projects: dict[str, Path] = {}
    for folder in sorted(REPO.parent.iterdir()):
        pyproject = folder / "pyproject.toml"
        if folder == REPO or not pyproject.is_file():
            continue
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except OSError, tomllib.TOMLDecodeError:
            continue
        name = data.get("project", {}).get("name") or (
            data.get("tool", {}).get("poetry", {}).get("name")
        )
        if name:
            projects[normalize(name)] = folder
    return projects


def pip(*args: str) -> None:
    """Run pip with the interpreter running this script."""
    # The arguments come from this repository's own files and folder names
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pip", "install", *args], check=True
    )


def main() -> None:
    """Install the test requirements, then the manifest requirements."""
    pip("-U", "pip")
    pip("-r", str(REPO / "requirements_test.txt"), "pre-commit", "ruff")

    requirements = json.loads(MANIFEST.read_text(encoding="utf-8"))["requirements"]
    siblings = sibling_projects()
    for requirement in requirements:
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        folder = siblings.get(normalize(match.group())) if match else None
        if folder is not None:
            print(f"Installing {folder.name} in editable mode for {requirement}")
            pip("-e", str(folder))
        else:
            pip(requirement)


if __name__ == "__main__":
    main()
