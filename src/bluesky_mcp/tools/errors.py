"""Translate client-layer and argument errors into MCP tool errors.

Tool errors are shown to the model, so every message says what went wrong and,
where possible, how to fix it. Messages never contain secrets.
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from bluesky_mcp.bluesky import (
    AccountRequiredError,
    AuthError,
    BlueskyError,
    InvalidRequestError,
    NotFoundError,
    RateLimitedError,
    ScopeError,
    UpstreamError,
)
from bluesky_mcp.params import InvalidArgumentError
from bluesky_mcp.safety import WriteRefusedError

logger = logging.getLogger(__name__)


def to_tool_error(exc: Exception) -> ToolError:  # noqa: PLR0911
    """Build the user-facing ToolError for a known exception."""
    match exc:
        case InvalidArgumentError():
            return ToolError(f"Invalid argument: {exc}")
        case WriteRefusedError():
            return ToolError(f"Refused: {exc}")
        case NotFoundError():
            return ToolError(f"Not found: {exc} Check the reference and try again.")
        case RateLimitedError():
            return ToolError(f"{exc} Do not retry immediately.")
        case AccountRequiredError():
            return ToolError(f"Not available: {exc}")
        case ScopeError():
            return ToolError(f"Not allowed: {exc}")
        case AuthError():
            return ToolError(f"Authentication error: {exc}")
        case InvalidRequestError():
            return ToolError(f"{exc} Adjust the arguments and try again.")
        case UpstreamError():
            return ToolError(f"{exc}")
        case _:
            return ToolError(f"Bluesky error: {exc}")


@contextmanager
def translate_errors() -> Generator[None]:
    """Turn our known errors raised inside into ``ToolError``; bugs pass through."""
    try:
        yield
    except (BlueskyError, InvalidArgumentError, WriteRefusedError) as exc:
        logger.info("tool error", extra={"error_type": type(exc).__name__})
        raise to_tool_error(exc) from None
