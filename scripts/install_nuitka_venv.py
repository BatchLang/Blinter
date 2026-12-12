#!/usr/bin/env python3
"""Install the pinned Nuitka build environment into ./venv.

The interpreter is the ``UV_PYTHON`` environment variable. ``astral-sh/setup-uv``
sets that variable from the workflow ``python-version`` input, so the Nuitka
build tracks the same pin as the rest of CI.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import os
from pathlib import Path
import subprocess
import sys

logger = logging.getLogger("blinter.install_nuitka_venv")
_ROOT = Path(__file__).resolve().parent.parent
_PYTHON_ENV = "UV_PYTHON"


def _python_version(environ: Mapping[str, str]) -> str | None:
    """Return the ``UV_PYTHON`` version used to create the Nuitka venv."""
    raw = environ.get(_PYTHON_ENV, "")
    version = raw.strip()
    if version and not any(character.isspace() for character in version):
        return version
    logger.error(
        "%s must be a Python version with no whitespace, got %r",
        _PYTHON_ENV,
        raw,
    )
    return None


def _commands(python_version: str) -> tuple[tuple[str, ...], ...]:
    """Return the uv commands that create ./venv and install into it."""
    return (
        ("uv", "venv", "venv", "--python", python_version),
        ("uv", "pip", "install", "--python", "venv", "-r", "requirements-exe.txt"),
        (
            "uv",
            "pip",
            "install",
            "--python",
            "venv",
            "--upgrade",
            "-r",
            "requirements.txt",
            "--no-binary",
            "charset-normalizer",
        ),
        ("uv", "pip", "install", "--python", "venv", "-e", "."),
    )


def main() -> int:
    """Create ./venv and install the pinned Nuitka build dependencies."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    python_version = _python_version(os.environ)
    if python_version is None:
        return 1
    logger.info("Nuitka build Python is %s", python_version)
    for command in _commands(python_version):
        logger.info("Running %s", " ".join(command))
        completed = subprocess.run(command, cwd=_ROOT, check=False)
        if completed.returncode != 0:
            logger.error("%s exited %s", command[0], completed.returncode)
            return completed.returncode
    logger.info("Nuitka build environment is ready in %s", _ROOT / "venv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
