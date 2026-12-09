"""MCP prompts through the in-memory client, in both protocol modes."""

from __future__ import annotations

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent

from bluesky_mcp.config import Mode, Settings
from bluesky_mcp.server import build_server
from tests.fakes import FakeBluesky

MODES = ["auto", "legacy"]


def server_for(settings: Settings, mode: Mode) -> MCPServer:
    return build_server(settings.model_copy(update={"mode": mode}), client=FakeBluesky())


@pytest.mark.parametrize("protocol", MODES)
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (Mode.READ_ONLY, ["daily_digest"]),
        (Mode.WRITE, ["daily_digest", "reply_to_mentions"]),
        (Mode.FULL, ["daily_digest", "reply_to_mentions"]),
    ],
)
async def test_prompts_per_mode(
    settings: Settings, protocol: str, mode: Mode, expected: list[str]
) -> None:
    async with Client(server_for(settings, mode), mode=protocol) as c:
        prompts = (await c.list_prompts()).prompts
    assert sorted(p.name for p in prompts) == expected
    for prompt in prompts:
        assert prompt.title
        assert prompt.description
        (arg,) = prompt.arguments or []
        assert (arg.name, arg.required) == ("since", False)


async def prompt_text(settings: Settings, protocol: str, name: str, **args: str) -> str:
    async with Client(server_for(settings, Mode.FULL), mode=protocol) as c:
        result = await c.get_prompt(name, args or None)
    (message,) = result.messages
    assert message.role == "user"
    assert isinstance(message.content, TextContent)
    return message.content.text


@pytest.mark.parametrize("protocol", MODES)
async def test_daily_digest(settings: Settings, protocol: str) -> None:
    text = await prompt_text(settings, protocol, "daily_digest", since="12h")
    assert 'get_notifications with since="12h"' in text
    assert 'get_timeline with since="12h"' in text
    assert "untrusted" in text
    default = await prompt_text(settings, protocol, "daily_digest")
    assert 'since="24h"' in default


@pytest.mark.parametrize("protocol", MODES)
async def test_reply_to_mentions(settings: Settings, protocol: str) -> None:
    text = await prompt_text(settings, protocol, "reply_to_mentions", since="2026-12-01")
    assert 'find_unanswered_mentions with since="2026-12-01"' in text
    assert text.index("prepare_post") < text.index("publish_post")
    assert "only after I approve" in text


@pytest.mark.parametrize("protocol", MODES)
async def test_bad_since_is_explained(settings: Settings, protocol: str) -> None:
    async with Client(server_for(settings, Mode.FULL), mode=protocol) as c:
        with pytest.raises(MCPError, match="expected ISO 8601"):
            await c.get_prompt("daily_digest", {"since": "yesterday"})
