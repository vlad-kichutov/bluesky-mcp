"""Structured JSON logging to stderr, with secret masking.

In stdio mode stdout carries the MCP protocol, so nothing may ever be logged there.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, TextIO

MASK = "***"

_NOISY_LOGGERS = ("httpx", "httpcore")

# Attributes every LogRecord has; anything else was passed via ``extra=`` and is emitted.
_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    """Format each record as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            payload["exc"] = record.exc_text
        return json.dumps(payload, default=str, ensure_ascii=False)


class SecretMaskingFilter(logging.Filter):
    """Replace known secret values with ``***`` in the message, args and extras.

    Masking happens on the rendered message, so secrets interpolated through
    ``%s`` args are caught as well.
    """

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        # Longest first, so a secret that contains another is masked whole.
        self._secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def _mask(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        record.msg = self._mask(record.getMessage())
        record.args = None
        for key, value in list(vars(record).items()):
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            if isinstance(value, str):
                setattr(record, key, self._mask(value))
            elif not isinstance(value, int | float | bool | None):
                # Containers (the audit entry is a dict): check them as rendered JSON.
                rendered = json.dumps(value, default=str, ensure_ascii=False)
                if any(secret in rendered for secret in self._secrets):
                    setattr(record, key, self._mask(rendered))
        if record.exc_info and record.exc_info[1] is not None:
            # Render the traceback now so it can be masked, then drop the raw exception.
            record.exc_text = self._mask(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        if record.exc_text:
            record.exc_text = self._mask(record.exc_text)
        return True


def configure_logging(
    level: str = "INFO",
    *,
    secrets: Iterable[str] = (),
    stream: TextIO | None = None,
) -> None:
    """Install a single JSON handler on the root logger.

    Must run before ``MCPServer`` is created: the SDK calls ``logging.basicConfig``
    in its constructor, which is a no-op once the root logger has a handler.
    """
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SecretMaskingFilter(secrets))

    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)
    # HTTP clients log every request at INFO; keep them for warnings and errors only.
    for noisy in _NOISY_LOGGERS:
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
