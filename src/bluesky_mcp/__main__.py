"""Command-line entry point: ``bluesky-mcp`` (stdio transport)."""

from __future__ import annotations

import contextlib
import logging
import os
import sys

from bluesky_mcp import __version__
from bluesky_mcp.config import ConfigError, load_settings
from bluesky_mcp.http_transport import serve_http
from bluesky_mcp.log import configure_logging
from bluesky_mcp.server import build_server
from bluesky_mcp.telemetry import configure_tracing

EXIT_CONFIG_ERROR = 2

logger = logging.getLogger("bluesky_mcp")


def main() -> None:
    """Validate configuration, set up logging and serve MCP over stdio or HTTP."""
    try:
        settings = load_settings(os.environ)
    except ConfigError as exc:
        # Logging is not configured yet; stderr only, stdout stays clean.
        print(f"bluesky-mcp: {exc}", file=sys.stderr)  # noqa: T201
        sys.exit(EXIT_CONFIG_ERROR)

    secrets = [
        secret.get_secret_value()
        for secret in (settings.app_password, settings.http_token)
        if secret is not None
    ]
    configure_logging(settings.log_level, secrets=secrets)
    stop_tracing = configure_tracing(os.environ)
    try:
        server = build_server(settings)
    except ConfigError as exc:
        logger.error("invalid configuration", extra={"reason": str(exc)})  # noqa: TRY400
        sys.exit(EXIT_CONFIG_ERROR)
    logger.info(
        "starting",
        extra={
            "version": __version__,
            "mode": settings.mode.value,
            "transport": settings.transport,
        },
    )
    try:
        with contextlib.suppress(KeyboardInterrupt):
            if settings.transport == "http":
                serve_http(server, settings)
            else:
                server.run("stdio")
    finally:
        stop_tracing()  # flush spans still buffered
    logger.info("stopped")


if __name__ == "__main__":
    main()
