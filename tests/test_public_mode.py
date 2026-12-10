"""Public mode: no account, read-only access to public data."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client
from mcp.types import TextContent

from bluesky_mcp.config import ConfigError, Mode, load_settings
from bluesky_mcp.models import ThreadNode, ThreadResult
from bluesky_mcp.server import ACCOUNT_TOOLS, build_server
from tests.fakes import FakeBluesky, post

MODES = ["auto", "legacy"]
PUBLIC_CORE = {"get_thread", "get_profile"}
PUBLIC_ALL = PUBLIC_CORE | {
    "get_followers",
    "get_post_engagement",
    "search_users",
    "get_suggested_users",
    "get_feed",
    "search_feeds",
    "get_trending_topics",
    "get_lists",
    "get_list",
    "get_starter_pack",
    "get_post_stats",
}


def test_no_account_is_public_mode() -> None:
    settings = load_settings({})
    assert settings.public
    assert (settings.handle, settings.app_password, settings.mode) == (None, None, Mode.READ_ONLY)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"BLUESKY_HANDLE": "me.bsky.social"}, "BLUESKY_APP_PASSWORD is not set"),
        ({"BLUESKY_APP_PASSWORD": "abcd-efgh-ijkl-mnop"}, "BLUESKY_HANDLE is not set"),
        ({"BLUESKY_MODE": "write"}, "BLUESKY_MODE: public mode"),
        ({"BLUESKY_TOOLSETS": "dm"}, "BLUESKY_TOOLSETS: dm needs an account"),
    ],
)
def test_public_mode_refuses_what_needs_an_account(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as info:
        load_settings(env)
    assert "abcd-efgh" not in str(info.value)


@pytest.mark.parametrize(
    "service",
    ["https://pds.example.com", "https://pds.example.com/", "http://localhost:2583"],
)
def test_service_accepts_https_and_local_http(service: str) -> None:
    assert load_settings({"BLUESKY_SERVICE": service}).service == service.rstrip("/")


@pytest.mark.parametrize(
    "service",
    ["http://pds.example.com", "ftp://pds.example.com", "pds.example.com", "https://x.com/?a=1"],
)
def test_service_rejects_other_addresses(service: str) -> None:
    with pytest.raises(ConfigError, match="BLUESKY_SERVICE: must be the https://"):
        load_settings({"BLUESKY_SERVICE": service})


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("toolsets", "expected"), [("", PUBLIC_CORE), ("all", PUBLIC_ALL)])
async def test_public_tools_prompts_and_resources(
    mode: str, toolsets: str, expected: set[str]
) -> None:
    settings = load_settings({"BLUESKY_TOOLSETS": toolsets} if toolsets else {})
    server = build_server(settings, client=FakeBluesky(public=True))
    async with Client(server, mode=mode) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
        prompts = {p.name for p in (await c.list_prompts()).prompts}
        resources = {str(r.uri) for r in (await c.list_resources()).resources}
        guide = await c.read_resource("bluesky://guide")
        study = await c.get_prompt("study_account", {"actor": "bsky.app"})
    assert tools == expected
    assert not tools & ACCOUNT_TOOLS
    assert prompts == {"study_account"}
    assert resources == {"bluesky://guide"}
    assert "public mode" in str(guide.contents[0]).lower()
    assert "Public mode" in (server.instructions or "")
    text = study.messages[0].content
    assert isinstance(text, TextContent)
    assert "get_profile" in text.text and "search_posts" not in text.text


async def call(fake: FakeBluesky, name: str, **args: Any) -> Any:
    settings = load_settings({"BLUESKY_TOOLSETS": "all"})
    async with Client(build_server(settings, client=fake)) as c:
        return await c.call_tool(name, args)


async def test_post_stats_without_an_account() -> None:
    fake = FakeBluesky(public=True)
    found = post("p1", "alice")
    fake.threads[found.uri] = ThreadResult(parents=[], thread=ThreadNode(post=found))
    result = await call(fake, "get_post_stats", post=found.uri)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    assert "your_median" not in result.structured_content
    assert not fake.called("get_author_feed")


async def test_own_lists_need_an_account() -> None:
    result = await call(FakeBluesky(public=True), "get_lists")
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert "Not available: This needs a Bluesky account" in block.text
    assert "BLUESKY_HANDLE" in block.text
