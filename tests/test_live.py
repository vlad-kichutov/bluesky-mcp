"""Live tests against the real Bluesky network, read-only.

Run with a TEST account (never your main one):

    uv run --env-file .env pytest --run-live tests/test_live.py

All tests share one event loop and one client, so the whole module logs in once
(Bluesky allows 30 logins per 5 minutes).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from mcp import Client
from mcp.types import CallToolResult, TextContent

from bluesky_mcp.bluesky import AtprotoBlueskyClient
from bluesky_mcp.config import ConfigError, Mode, Settings, Toolset, load_settings
from bluesky_mcp.safety import AuditLog, PreviewStore, WriteBudget, WriteSafety
from bluesky_mcp.server import build_server

pytestmark = [pytest.mark.live, pytest.mark.asyncio(loop_scope="module")]


@pytest.fixture(scope="module")
def live_settings() -> Settings:
    try:
        settings = load_settings(os.environ)
    except ConfigError as exc:
        pytest.skip(f"live tests need a test account in env: {exc}")
    if settings.public:
        pytest.skip("live tests need a test account in env (BLUESKY_HANDLE)")
    return settings


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def live_client(live_settings: Settings) -> AsyncIterator[AtprotoBlueskyClient]:
    client = AtprotoBlueskyClient.from_settings(live_settings)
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


async def eventually(mcp: Client, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call ``tool`` until it succeeds and changes something, for up to ~15 seconds."""
    data: dict[str, Any] = {}
    for _ in range(15):
        result = await mcp.call_tool(tool, args)
        if not result.is_error and result.structured_content is not None:
            data = result.structured_content
            if data["changed"]:
                return data
        await asyncio.sleep(1)
    return data


async def test_write_round_trip(
    live_settings: Settings, live_client: AtprotoBlueskyClient, tmp_path: Path
) -> None:
    """Post, like, unlike and delete on the TEST account, cleaning up after itself."""
    settings = live_settings.model_copy(update={"mode": Mode.FULL, "require_confirmation": False})
    safety = WriteSafety(
        previews=PreviewStore(),
        budget=WriteBudget(10),
        audit=AuditLog(tmp_path / "audit.jsonl"),
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    text = f"bluesky-mcp live test {stamp} https://github.com #mcp (will be deleted)"
    server = build_server(settings, client=live_client, safety=safety)
    async with Client(server) as mcp:
        preview = await mcp.call_tool("prepare_post", {"text": text})
        assert not preview.is_error, preview.content
        assert preview.structured_content is not None
        facets = preview.structured_content["parts"][0]["facets"]
        assert {f["type"] for f in facets} == {"link", "tag"}

        published = await mcp.call_tool(
            "publish_post", {"preview_id": preview.structured_content["preview_id"]}
        )
        assert not published.is_error, published.content
        assert published.structured_content is not None
        url = published.structured_content["posts"][0]["url"]
        try:
            # The AppView indexes new records a few seconds after they are written.
            liked = await eventually(mcp, "like_post", {"post": url})
            assert liked["changed"] is True
            unliked = await eventually(mcp, "unlike_post", {"post": url})
            assert unliked["changed"] is True
        finally:
            deleted = await mcp.call_tool("delete_post", {"post": url})
            assert not deleted.is_error, deleted.content
    results = [
        json.loads(line)["result"] for line in (tmp_path / "audit.jsonl").read_text().splitlines()
    ]
    # publish, like, unlike, delete. While the AppView catches up, a retry may end
    # in "error" (not found yet) or "refused" (state changed after the question).
    assert results.count("ok") == 4
    assert set(results) <= {"ok", "error", "refused"}


async def test_image_post_with_gates(
    live_settings: Settings, live_client: AtprotoBlueskyClient, tmp_path: Path
) -> None:
    """Post an image with alt text, no replies and no quotes, then delete it (TEST account)."""
    from PIL import Image  # noqa: PLC0415 - only this test needs Pillow

    folder = tmp_path / "media"
    folder.mkdir()
    Image.new("RGB", (64, 48), (20, 120, 200)).save(folder / "blue.jpg")
    settings = live_settings.model_copy(
        update={"mode": Mode.FULL, "require_confirmation": False, "media_dir": folder}
    )
    safety = WriteSafety(
        previews=PreviewStore(), budget=WriteBudget(10), audit=AuditLog(tmp_path / "a.jsonl")
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    server = build_server(settings, client=live_client, safety=safety)
    async with Client(server) as mcp:
        preview = await mcp.call_tool(
            "prepare_post",
            {
                "text": f"bluesky-mcp image test {stamp} (will be deleted)",
                "media": [{"path": "blue.jpg", "alt": "A plain blue rectangle"}],
                "who_can_reply": ["nobody"],
                "allow_quotes": False,
            },
        )
        assert not preview.is_error, preview.content
        assert preview.structured_content is not None
        assert preview.structured_content["records"] == 3
        published = await mcp.call_tool(
            "publish_post", {"preview_id": preview.structured_content["preview_id"]}
        )
        assert not published.is_error, published.content
        assert published.structured_content is not None
        url = published.structured_content["posts"][0]["url"]
        try:
            post: dict[str, Any] = {}
            for _ in range(15):
                thread = await mcp.call_tool("get_thread", {"post": url, "verbosity": "full"})
                if not thread.is_error and thread.structured_content is not None:
                    post = thread.structured_content["thread"]["post"]
                    break
                await asyncio.sleep(1)
            assert post["embed_kind"] == "images"
            assert post["embed"]["image_alts"] == [{"untrusted": "A plain blue rectangle"}]
        finally:
            deleted = await mcp.call_tool("delete_post", {"post": url})
            assert not deleted.is_error, deleted.content


async def test_social_round_trip(
    live_settings: Settings, live_client: AtprotoBlueskyClient, tmp_path: Path
) -> None:
    """Reads, then repost and mute on the TEST account, undone at the end."""
    settings = live_settings.model_copy(
        update={
            "mode": Mode.FULL,
            "require_confirmation": False,
            "toolsets": frozenset({Toolset.CORE, Toolset.SOCIAL}),
        }
    )
    safety = WriteSafety(
        previews=PreviewStore(), budget=WriteBudget(10), audit=AuditLog(tmp_path / "a.jsonl")
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    server = build_server(settings, client=live_client, safety=safety)
    async with Client(server) as mcp:

        async def ok(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            result = await mcp.call_tool(tool, args)
            assert not result.is_error, result.content
            assert result.structured_content is not None
            return result.structured_content

        followers = await ok("get_followers", {"actor": "bsky.app", "limit": 3})
        assert len(followers["items"]) == 3
        assert (await ok("search_users", {"query": "bluesky", "limit": 3}))["items"]
        await ok("get_suggested_users", {"similar_to": "bsky.app", "limit": 3})

        preview = await ok(
            "prepare_post", {"text": f"bluesky-mcp social test {stamp} (will be deleted)"}
        )
        url = (await ok("publish_post", {"preview_id": preview["preview_id"]}))["posts"][0]["url"]
        try:
            reposted = await eventually(mcp, "repost_post", {"post": url})
            assert reposted["changed"] is True
            await asyncio.sleep(3)  # let the AppView index the repost
            engagement = await ok("get_post_engagement", {"post": url, "kind": "reposts"})
            assert engagement["accounts"][0]["handle"] == live_settings.handle
            assert (await eventually(mcp, "unrepost_post", {"post": url}))["changed"] is True
            assert (await ok("mute_user", {"actor": "atproto.com"}))["changed"] is True
            assert (await ok("unmute_user", {"actor": "atproto.com"}))["changed"] is True
        finally:
            await ok("delete_post", {"post": url})


DISCOVER = "https://bsky.app/profile/bsky.app/feed/whats-hot"


async def test_feeds_round_trip(
    live_settings: Settings, live_client: AtprotoBlueskyClient, tmp_path: Path
) -> None:
    """Feeds, trends and a bookmark on the TEST account, removed at the end."""
    settings = live_settings.model_copy(
        update={
            "mode": Mode.WRITE,
            "require_confirmation": False,
            "toolsets": frozenset({Toolset.CORE, Toolset.FEEDS}),
        }
    )
    safety = WriteSafety(
        previews=PreviewStore(), budget=WriteBudget(10), audit=AuditLog(tmp_path / "a.jsonl")
    )
    async with Client(build_server(settings, client=live_client, safety=safety)) as mcp:

        async def ok(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            result = await mcp.call_tool(tool, args)
            assert not result.is_error, result.content
            assert result.structured_content is not None
            return result.structured_content

        posts = (await ok("get_feed", {"feed": DISCOVER, "limit": 5}))["items"]
        assert posts
        assert (await ok("search_feeds", {"query": "science", "limit": 3}))["items"]
        await ok("get_saved_feeds", {})
        await ok("get_trending_topics", {"limit": 5})
        await ok("get_bookmarks", {"limit": 5})
        target = posts[0]["url"]
        added = await ok("bookmark_post", {"post": target})
        try:
            assert added["changed"] is True
        finally:
            removed = await eventually(mcp, "unbookmark_post", {"post": target})
        assert removed["changed"] is True


async def test_lists_round_trip(
    live_settings: Settings, live_client: AtprotoBlueskyClient, tmp_path: Path
) -> None:
    """A list on the TEST account: create, add, read, remove, delete."""
    settings = live_settings.model_copy(
        update={
            "mode": Mode.FULL,
            "require_confirmation": False,
            "toolsets": frozenset({Toolset.CORE, Toolset.LISTS}),
        }
    )
    safety = WriteSafety(
        previews=PreviewStore(), budget=WriteBudget(10), audit=AuditLog(tmp_path / "a.jsonl")
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    async with Client(build_server(settings, client=live_client, safety=safety)) as mcp:

        async def ok(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            result = await mcp.call_tool(tool, args)
            assert not result.is_error, result.content
            assert result.structured_content is not None
            return result.structured_content

        created = await ok(
            "create_list", {"name": f"mcp test {stamp}", "description": "deleted soon"}
        )
        uri = created["record_uri"]
        try:
            assert created["changed"] is True
            added = await eventually(mcp, "add_to_list", {"list": uri, "actor": "bsky.app"})
            assert added["changed"] is True
            await asyncio.sleep(3)  # let the AppView index the member
            members = (await ok("get_list", {"list": uri}))["members"]
            assert [m["handle"] for m in members] == ["bsky.app"]
            assert (await ok("add_to_list", {"list": uri, "actor": "bsky.app"}))["changed"] is False
            removed = await ok("remove_from_list", {"list": uri, "actor": "bsky.app"})
            assert removed["changed"] is True
        finally:
            deleted = await eventually(mcp, "delete_list", {"list": uri})
        assert deleted["changed"] is True


async def test_analytics(live_settings: Settings, live_client: AtprotoBlueskyClient) -> None:
    settings = live_settings.model_copy(
        update={"toolsets": frozenset({Toolset.CORE, Toolset.ANALYTICS})}
    )
    async with Client(build_server(settings, client=live_client)) as mcp:
        stats = await mcp.call_tool("get_my_stats", {"days": 30})
        assert not stats.is_error, stats.content
        assert stats.structured_content is not None
        assert stats.structured_content["followers"] is not None
        feed = await mcp.call_tool("get_profile", {"actor": "bsky.app"})
        assert feed.structured_content is not None
        url = feed.structured_content["recent_posts"][0]["url"]
        one = await mcp.call_tool("get_post_stats", {"post": url})
        assert not one.is_error, one.content
        assert one.structured_content is not None
        assert one.structured_content["engagement"]["likes"] >= 0


async def test_dm_reads(live_settings: Settings, live_client: AtprotoBlueskyClient) -> None:
    """Reads only: a live test never messages a real person. Without DM access
    on the app password, the error must say how to fix it."""
    settings = live_settings.model_copy(update={"toolsets": frozenset({Toolset.CORE, Toolset.DM})})
    async with Client(build_server(settings, client=live_client)) as mcp:
        result = await mcp.call_tool("list_conversations", {"limit": 5})
    if result.is_error:
        block = result.content[0]
        assert isinstance(block, TextContent)
        assert "Allow access to your direct messages" in block.text, block.text
    else:
        assert result.structured_content is not None
        assert "items" in result.structured_content


async def test_catch_up(live_settings: Settings, live_client: AtprotoBlueskyClient) -> None:
    async with Client(build_server(live_settings, client=live_client)) as mcp:
        result = await mcp.call_tool("catch_up", {"since": "7d"})
    assert not result.is_error, result.content
    assert result.structured_content is not None
    assert result.structured_content["timeline_scanned"] >= 0
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert len(block.text) < 6_000


async def test_public_mode_needs_no_account() -> None:
    """Public mode reads the public AppView with no credentials at all."""
    settings = load_settings({"BLUESKY_TOOLSETS": "all"})
    client = AtprotoBlueskyClient.from_settings(settings)
    try:
        async with Client(build_server(settings, client=client)) as mcp:
            profile = await mcp.call_tool("get_profile", {"actor": "bsky.app", "include_posts": 1})
            followers = await mcp.call_tool("get_followers", {"actor": "bsky.app", "limit": 2})
            known = await mcp.call_tool(
                "get_followers", {"actor": "bsky.app", "which": "known_followers"}
            )
    finally:
        await client.aclose()
    assert not profile.is_error, profile.content
    assert profile.structured_content is not None
    assert profile.structured_content["profile"]["handle"] == "bsky.app"
    assert not followers.is_error, followers.content
    assert known.is_error
    block = known.content[0]
    assert isinstance(block, TextContent)
    assert "needs a Bluesky account" in block.text
