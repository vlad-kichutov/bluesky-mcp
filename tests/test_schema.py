"""Compact input schemas: less noise for the model, same validation on the server."""

from __future__ import annotations

from typing import Any

from mcp import Client

from bluesky_mcp.config import Settings
from bluesky_mcp.schema import compact_input_schema
from bluesky_mcp.server import build_server
from tests.fakes import FakeBluesky

SCHEMA: dict[str, Any] = {
    "title": "toolArguments",
    "type": "object",
    "required": ["query"],
    "properties": {
        "query": {"title": "Query", "type": "string", "maxLength": 500},
        "since": {
            "title": "Since",
            "anyOf": [{"type": "string", "maxLength": 64}, {"type": "null"}],
            "default": None,
            "description": "When.",
        },
        "limit": {"title": "Limit", "type": "integer", "default": 20},
        # Not collapsed: the default is not null, or there is more than one real type.
        "mode": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": "x"},
        "either": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
    },
}


def test_compact_input_schema() -> None:
    compact = compact_input_schema(SCHEMA)
    assert "title" not in compact
    assert compact["required"] == ["query"]
    props = compact["properties"]
    assert props["query"] == {"type": "string", "maxLength": 500}
    assert props["since"] == {"type": "string", "maxLength": 64, "description": "When."}
    assert props["limit"] == {"type": "integer", "default": 20}
    assert props["mode"] == SCHEMA["properties"]["mode"]
    assert props["either"] == SCHEMA["properties"]["either"]
    assert SCHEMA["properties"]["since"]["title"] == "Since"  # the input is not mutated


async def test_explicit_null_is_still_accepted(settings: Settings) -> None:
    async with Client(build_server(settings, client=FakeBluesky())) as c:
        result = await c.call_tool("get_timeline", {"since": None, "cursor": None})
    assert not result.is_error
