"""Scholia backend package metadata and version export."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("scholia")
except PackageNotFoundError:  # pragma: no cover - editable/uninstalled fallback
    __version__ = "0.1.0"

__all__ = ["__version__"]
