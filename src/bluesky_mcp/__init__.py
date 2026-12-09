"""Safe, Python-native MCP server for Bluesky (unofficial)."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("bluesky-mcp")
except PackageNotFoundError:  # pragma: no cover - only when running from a raw checkout
    __version__ = "0.0.0"

__all__ = ["__version__"]
