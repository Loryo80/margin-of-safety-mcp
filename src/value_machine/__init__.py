"""Value Machine: research lab on Buffett-style value investing (no trading)."""
from __future__ import annotations

from importlib import metadata

_DISTRIBUTIONS = ("value-machine", "margin-of-safety-mcp")


def _read_version() -> str:
    """Version installee (depot de recherche, puis paquet publie) ; sinon celle du source."""
    for name in _DISTRIBUTIONS:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return "0.1.17"  # source checkout, not installed


__version__ = _read_version()

__all__ = ["__version__"]
