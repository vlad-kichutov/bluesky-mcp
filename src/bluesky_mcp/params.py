"""Shared tool parameter types and parsing (time ranges, pagination, verbosity)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field

DEFAULT_LIMIT = 20
MAX_LIMIT = 50

Limit = Annotated[
    int, Field(ge=1, le=MAX_LIMIT, description=f"Max items to return (1-{MAX_LIMIT}).")
]
Cursor = Annotated[
    str | None,
    Field(max_length=2000, description="Opaque cursor from a previous next_cursor."),
]
Verbosity = Annotated[
    Literal["compact", "full"],
    Field(description="compact (default): essentials; full: adds embeds, languages, links."),
]
TimeArg = Annotated[
    str | None,
    Field(
        max_length=64,
        description="ISO 8601 time or relative period such as 30m, 24h, 7d, 2w.",
    ),
]

_RELATIVE_RE = re.compile(r"^\s*(\d{1,5})\s*([mhdw])\s*$", re.IGNORECASE)
_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
MAX_RELATIVE = timedelta(days=366)


class InvalidArgumentError(ValueError):
    """A tool argument is malformed. The message tells the model how to fix it."""


def parse_time(value: str, *, name: str, now: datetime | None = None) -> datetime:
    """Parse an ISO 8601 timestamp or a relative period into an aware UTC datetime.

    A relative period ``24h`` means "24 hours before now".
    """
    now = now or datetime.now(UTC)
    match = _RELATIVE_RE.match(value)
    if match:
        amount, unit = int(match.group(1)), match.group(2).lower()
        delta = timedelta(**{_UNITS[unit]: amount})
        if delta > MAX_RELATIVE:
            raise InvalidArgumentError(f"{name}: relative period is too long (max 366d).")
        return now - delta
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise InvalidArgumentError(
            f"{name}: expected ISO 8601 (e.g. 2026-12-01T09:00:00Z) "
            "or a relative period (e.g. 30m, 24h, 7d, 2w)."
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_optional_time(
    value: str | None, *, name: str, now: datetime | None = None
) -> datetime | None:
    """``parse_time`` for optional arguments."""
    if value is None or not value.strip():
        return None
    return parse_time(value, name=name, now=now)


def to_iso(value: datetime) -> str:
    """Format a datetime the way the Bluesky API expects (UTC, ``Z`` suffix)."""
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
