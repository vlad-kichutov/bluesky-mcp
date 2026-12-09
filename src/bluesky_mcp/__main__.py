"""Command-line entry point: ``bluesky-mcp`` (stdio transport)."""

from __future__ import annotations

import contextlib
import logging
import os
import sys

from bluesky_mcp import __version__
from bluesky_mcp.config import ConfigError, load_settings
from bluesky_mcp.log import configure_logging
from bluesky_mcp.server import build_server

EXIT_CONFIG_ERROR = 2

logger = logging.getLogger("bluesky_mcp")


def main() -> None:
    """Validate configuration, set up logging and serve MCP over stdio."""
    try:
        settings = load_settings(os.environ)
    except ConfigError as exc:
        # Logging is not configured yet; stderr only, stdout stays clean.
        print(f"bluesky-mcp: {exc}", file=sys.stderr)  # noqa: T201
        sys.exit(EXIT_CONFIG_ERROR)

    configure_logging(settings.log_level, secrets=[settings.app_password.get_secret_value()])
    server = build_server(settings)
    logger.info(
        "starting",
        extra={"version": __version__, "mode": settings.mode.value, "transport": "stdio"},
    )
    with contextlib.suppress(KeyboardInterrupt):
        server.run("stdio")
    logger.info("stopped")


if __name__ == "__main__":
    main()
