"""Protocol tests through the in-memory MCP client, in both protocol modes."""

from __future__ import annotations

import pytest
from mcp import Client

from bluesky_mcp import __version__
from bluesky_mcp.config import Settings
from bluesky_mcp.server import INSTRUCTIONS, SERVER_NAME, build_server

MODES = ["auto", "legacy"]


@pytest.mark.parametrize("mode", MODES)
async def test_server_connects_and_lists_no_tools(settings: Settings, mode: str) -> None:
    async with Client(build_server(settings), mode=mode) as client:
        tools = await client.list_tools()
    assert tools.tools == []


def test_server_metadata(settings: Settings) -> None:
    server = build_server(settings)
    assert server.name == SERVER_NAME
    assert server.instructions == INSTRUCTIONS
    assert server.version == __version__
    assert "untrusted" in INSTRUCTIONS
