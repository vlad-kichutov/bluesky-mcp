"""MCP prompts through the in-memory client, in both protocol modes."""

from __future__ import annotations

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.server import build_server
from tests.fakes import FakeBluesky

MODES = ["auto", "legacy"]


def server_for(settings: Settings, mode: Mode) -> MCPServer:
    return build_server(settings.model_copy(update={"mode": mode}), client=FakeBluesky())


READS = ["clean_up", "daily_digest", "study_account"]
WRITES = ["draft_thread", "reply_to_mentions"]
ARGS = {
    "daily_digest": ("since", False),
    "reply_to_mentions": ("since", False),
    "study_account": ("actor", True),
    "clean_up": ("days", False),
    "weekly_report": ("days", False),
    "draft_thread": ("notes", True),
}


@pytest.mark.parametrize("protocol", MODES)
@pytest.mark.parametrize(
    ("mode", "toolsets", "expected"),
    [
        (Mode.READ_ONLY, {Toolset.CORE}, READS),
        (Mode.WRITE, {Toolset.CORE}, sorted(READS + WRITES)),
        (Mode.FULL, {Toolset.CORE}, sorted(READS + WRITES)),
        (Mode.READ_ONLY, {Toolset.CORE, Toolset.ANALYTICS}, sorted([*READS, "weekly_report"])),
    ],
)
async def test_prompts_per_mode_and_toolset(
    settings: Settings, protocol: str, mode: Mode, toolsets: set[Toolset], expected: list[str]
) -> None:
    configured = settings.model_copy(update={"toolsets": frozenset(toolsets)})
    async with Client(server_for(configured, mode), mode=protocol) as c:
        prompts = (await c.list_prompts()).prompts
    assert sorted(p.name for p in prompts) == expected
    for prompt in prompts:
        assert prompt.title
        assert prompt.description
        (arg,) = prompt.arguments or []
        assert (arg.name, arg.required) == ARGS[prompt.name]


async def prompt_text(
    settings: Settings,
    protocol: str,
    name: str,
    mode: Mode = Mode.FULL,
    toolsets: frozenset[Toolset] = frozenset(Toolset),
    **args: str,
) -> str:
    configured = settings.model_copy(update={"toolsets": toolsets})
    async with Client(server_for(configured, mode), mode=protocol) as c:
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


@pytest.mark.parametrize("protocol", MODES)
async def test_study_account(settings: Settings, protocol: str) -> None:
    text = await prompt_text(
        settings, protocol, "study_account", actor="https://bsky.app/profile/alice.bsky.social"
    )
    assert 'get_profile with actor="alice.bsky.social"' in text
    assert 'query="*", author="alice.bsky.social"' in text
    assert 'which="known_followers"' in text
    core = await prompt_text(
        settings,
        protocol,
        "study_account",
        toolsets=frozenset({Toolset.CORE}),
        actor="bob.bsky.social",
    )
    assert "get_followers" not in core


@pytest.mark.parametrize("protocol", MODES)
async def test_clean_up_deletes_only_in_full_mode(settings: Settings, protocol: str) -> None:
    full = await prompt_text(settings, protocol, "clean_up", days="14")
    assert f'author="{settings.handle}", since="14d"' in full
    assert "call delete_post" in full
    read_only = await prompt_text(settings, protocol, "clean_up", mode=Mode.READ_ONLY)
    assert 'since="30d"' in read_only
    assert "Do not delete or change anything" in read_only


@pytest.mark.parametrize("protocol", MODES)
async def test_weekly_report(settings: Settings, protocol: str) -> None:
    text = await prompt_text(settings, protocol, "weekly_report")
    assert "get_my_stats with days=7" in text
    assert "get_post_stats" in text


@pytest.mark.parametrize("protocol", MODES)
async def test_draft_thread(settings: Settings, protocol: str) -> None:
    text = await prompt_text(settings, protocol, "draft_thread", notes="  MCP is neat.\nWhy: x ")
    assert text.endswith("<notes>\nMCP is neat.\nWhy: x\n</notes>")
    assert text.index("prepare_post") < text.index("publish_post")
    assert "Do not publish anything yet" in text


@pytest.mark.parametrize("protocol", MODES)
@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("study_account", {"actor": "not a handle"}, "actor"),
        ("clean_up", {"days": "100"}, "1 to 90"),
        ("weekly_report", {"days": "a week"}, "1 to 90"),
        ("draft_thread", {"notes": "   "}, "notes"),
        ("draft_thread", {"notes": "x" * 20_001}, "at most"),
    ],
)
async def test_bad_arguments_are_explained(
    settings: Settings, protocol: str, name: str, args: dict[str, str], error: str
) -> None:
    configured = settings.model_copy(update={"toolsets": frozenset(Toolset)})
    async with Client(server_for(configured, Mode.FULL), mode=protocol) as c:
        with pytest.raises(MCPError, match=error):
            await c.get_prompt(name, args)
