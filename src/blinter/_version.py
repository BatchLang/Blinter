"""Package version resolution."""

from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
import logging

__author__ = "tboy1337"

__license__ = "AGPL-3.0-or-later"

_PACKAGE_NAME = "Blinter"

logger = logging.getLogger(__name__)

# The generated module is absent from source checkouts.
# Pylint reports import-error and a false cycle through blinter/__init__.py.
_BAKED_VERSION: str | None
try:
    from ._build_version import (  # pylint: disable=import-error,cyclic-import
        VERSION as _BAKED_VERSION,
    )
except ImportError:
    logger.debug("Build version module is not present")
    _BAKED_VERSION = None

_version_from_checkout: Callable[[], str | None] | None
try:
    from ._version_checkout import version_from_checkout as _version_from_checkout
except ImportError:
    logger.debug("Checkout version module is not present")
    _version_from_checkout = None


def _installed_version() -> str:
    """Return the version recorded in installed package metadata."""
    try:
        installed = version(_PACKAGE_NAME)
    except PackageNotFoundError:
        logger.debug("Package metadata for %s was not found", _PACKAGE_NAME)
        return "unknown"
    logger.debug("Using installed metadata version %s", installed)
    return installed


def get_version() -> str:
    """Return the package version."""
    if isinstance(_BAKED_VERSION, str) and _BAKED_VERSION:
        logger.debug("Using build-time version %s", _BAKED_VERSION)
        return _BAKED_VERSION
    if _version_from_checkout is not None:
        checkout_version = _version_from_checkout()
        if checkout_version:
            logger.debug("Using checkout version %s", checkout_version)
            return checkout_version
    return _installed_version()


__version__ = get_version()
