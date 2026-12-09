from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bluesky_mcp.params import InvalidArgumentError, parse_optional_time, parse_time, to_iso

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "delta"),
    [
        ("30m", timedelta(minutes=30)),
        ("24h", timedelta(hours=24)),
        (" 7D ", timedelta(days=7)),
        ("2w", timedelta(weeks=2)),
    ],
)
def test_relative(value: str, delta: timedelta) -> None:
    assert parse_time(value, name="since", now=NOW) == NOW - delta


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-01T09:00:00Z", datetime(2026, 12, 1, 9, tzinfo=UTC)),
        ("2026-12-01T12:00:00+03:00", datetime(2026, 12, 1, 9, tzinfo=UTC)),
        ("2026-12-01T09:00:00", datetime(2026, 12, 1, 9, tzinfo=UTC)),
        ("2026-12-01", datetime(2026, 12, 1, tzinfo=UTC)),
    ],
)
def test_iso(value: str, expected: datetime) -> None:
    assert parse_time(value, name="since", now=NOW) == expected


@pytest.mark.parametrize("value", ["yesterday", "24", "h", "-1d", "1y", "2026-13-01"])
def test_invalid(value: str) -> None:
    with pytest.raises(InvalidArgumentError, match="since"):
        parse_time(value, name="since", now=NOW)


def test_too_long_relative() -> None:
    with pytest.raises(InvalidArgumentError, match="too long"):
        parse_time("400d", name="since", now=NOW)


def test_optional() -> None:
    assert parse_optional_time(None, name="since") is None
    assert parse_optional_time("  ", name="since") is None
    assert parse_optional_time("1h", name="since", now=NOW) == NOW - timedelta(hours=1)


def test_parse_time_defaults_to_current_time() -> None:
    before = datetime.now(UTC)
    assert before - timedelta(hours=1, seconds=5) <= parse_time("1h", name="x") <= datetime.now(UTC)


def test_to_iso() -> None:
    assert to_iso(datetime(2026, 12, 1, 9, 0, 5, 123456, tzinfo=UTC)) == "2026-12-01T09:00:05.123Z"
