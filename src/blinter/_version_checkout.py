"""Version lookup for a source checkout."""

import logging
from pathlib import Path
import re

logger = logging.getLogger(__name__)

_PROJECT_NAME_RE = re.compile(
    r"""^\s*name\s*=\s*['"]Blinter['"]\s*$""",
    re.MULTILINE | re.IGNORECASE,
)


def _source_checkout_pyproject() -> Path | None:
    """Return pyproject.toml for a src/ checkout of this project."""
    package_dir = Path(__file__).resolve().parent
    if package_dir.parent.name != "src":
        logger.debug("Package directory %s is not a src/ checkout", package_dir)
        return None
    pyproject = package_dir.parent.parent / "pyproject.toml"
    if not pyproject.is_file():
        logger.debug("pyproject.toml is missing at %s", pyproject)
        return None
    text = pyproject.read_text(encoding="utf-8")
    if _PROJECT_NAME_RE.search(text) is None:
        logger.debug(
            "pyproject.toml at %s does not declare name = Blinter",
            pyproject,
        )
        return None
    return pyproject


def _version_from_pyproject(pyproject: Path) -> str | None:
    """Read the version assignment from a pyproject.toml file."""
    for line in pyproject.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith("version = "):
            continue
        parsed = stripped.split("=", 1)[1].strip().strip('"').strip("'")
        if not parsed:
            logger.debug("pyproject.toml at %s has an empty version", pyproject)
            return None
        logger.debug("Parsed pyproject.toml version %s", parsed)
        return parsed
    logger.debug("pyproject.toml at %s has no version assignment", pyproject)
    return None


def version_from_checkout() -> str | None:
    """Return the project version for a src checkout of Blinter."""
    pyproject = _source_checkout_pyproject()
    if pyproject is None:
        return None
    return _version_from_pyproject(pyproject)
