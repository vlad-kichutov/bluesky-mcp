"""Protocol tests through the in-memory MCP client, in both protocol modes."""

from __future__ import annotations

import pytest
from mcp import Client

from bluesky_mcp import __version__
from bluesky_mcp.config import Settings
from bluesky_mcp.server import INSTRUCTIONS, SERVER_NAME, build_server
from tests.fakes import FakeBluesky

MODES = ["auto", "legacy"]
READ_TOOLS = [
    "get_notifications",
    "find_unanswered_mentions",
    "get_timeline",
    "search_posts",
    "get_thread",
    "get_profile",
]


@pytest.mark.parametrize("mode", MODES)
async def test_read_only_mode_exposes_read_tools(settings: Settings, mode: str) -> None:
    async with Client(build_server(settings, client=FakeBluesky()), mode=mode) as client:
        tools = await client.list_tools()
    assert sorted(t.name for t in tools.tools) == sorted(READ_TOOLS)


def test_server_metadata(settings: Settings) -> None:
    server = build_server(settings)  # default: real atproto client, no login until first call
    assert server.name == SERVER_NAME
    assert server.instructions == INSTRUCTIONS
    assert server.version == __version__
    assert "untrusted" in INSTRUCTIONS


async def test_owned_client_is_closed_on_shutdown(settings: Settings) -> None:
    server = build_server(settings)
    async with Client(server) as client:
        await client.list_tools()
    # Nothing to assert beyond a clean shutdown: the lazy client never logged in.
