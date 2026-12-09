"""Live tests against the real Bluesky network, read-only.

Run with a TEST account (never your main one):

    uv run --env-file .env pytest --run-live tests/test_live.py

All tests share one event loop and one client, so the whole module logs in once
(Bluesky allows 30 logins per 5 minutes).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from mcp import Client
from mcp.types import CallToolResult, TextContent

from bluesky_mcp.bluesky import AtprotoBlueskyClient
from bluesky_mcp.config import ConfigError, Settings, load_settings
from bluesky_mcp.server import build_server

pytestmark = [pytest.mark.live, pytest.mark.asyncio(loop_scope="module")]


@pytest.fixture(scope="module")
def live_settings() -> Settings:
    try:
        return load_settings(os.environ)
    except ConfigError as exc:
        pytest.skip(f"live tests need a test account in env: {exc}")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def live_client(live_settings: Settings) -> AsyncIterator[AtprotoBlueskyClient]:
    client = AtprotoBlueskyClient(live_settings.handle, live_settings.app_password)
    yield client
    await client.aclose()


async def call(
    settings: Settings, client: AtprotoBlueskyClient, name: str, **args: Any
) -> CallToolResult:
    async with Client(build_server(settings, client=client)) as mcp:
        result = await mcp.call_tool(name, args)
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert not result.is_error, block.text
    assert result.structured_content is not None
    return result


async def test_own_profile(live_settings: Settings, live_client: AtprotoBlueskyClient) -> None:
    result = await call(live_settings, live_client, "get_profile", actor=live_settings.handle)
    assert result.structured_content is not None
    assert result.structured_content["profile"]["handle"] == live_settings.handle


async def test_timeline_and_notifications(
    live_settings: Settings, live_client: AtprotoBlueskyClient
) -> None:
    await call(live_settings, live_client, "get_timeline", limit=5, since="7d")
    await call(live_settings, live_client, "get_notifications", limit=5)
    await call(live_settings, live_client, "find_unanswered_mentions", since="7d", limit=5)


async def test_search_then_thread(
    live_settings: Settings, live_client: AtprotoBlueskyClient
) -> None:
    found = await call(
        live_settings, live_client, "search_posts", query="bluesky", sort="top", limit=3
    )
    assert found.structured_content is not None
    items = found.structured_content["items"]
    assert items, "search returned nothing"
    thread = await call(live_settings, live_client, "get_thread", post=items[0]["url"], depth=2)
    assert thread.structured_content is not None
    assert thread.structured_content["thread"]["post"]["uri"] == items[0]["uri"]


async def test_public_profile_with_posts(
    live_settings: Settings, live_client: AtprotoBlueskyClient
) -> None:
    result = await call(
        live_settings,
        live_client,
        "get_profile",
        actor="https://bsky.app/profile/bsky.app",
        include_posts=2,
    )
    assert result.structured_content is not None
    assert result.structured_content["profile"]["handle"] == "bsky.app"
