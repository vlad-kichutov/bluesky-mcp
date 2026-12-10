"""Protocol tests through the in-memory MCP client, in both protocol modes."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp import Client

from bluesky_mcp import __version__
from bluesky_mcp.config import ConfigError, Mode, Settings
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
    "catch_up",
]


WRITE_TOOLS = ["prepare_post", "publish_post", "like_post", "follow_user"]
FULL_TOOLS = ["unlike_post", "unfollow_user", "delete_post"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("server_mode", "expected"),
    [
        (Mode.READ_ONLY, READ_TOOLS),
        (Mode.WRITE, READ_TOOLS + WRITE_TOOLS),
        (Mode.FULL, READ_TOOLS + WRITE_TOOLS + FULL_TOOLS),
    ],
)
async def test_mode_decides_which_tools_exist(
    settings: Settings, mode: str, server_mode: Mode, expected: list[str]
) -> None:
    configured = settings.model_copy(update={"mode": server_mode})
    async with Client(build_server(configured, client=FakeBluesky()), mode=mode) as client:
        tools = await client.list_tools()
    assert sorted(t.name for t in tools.tools) == sorted(expected)


async def test_write_tools_are_not_callable_in_read_only_mode(settings: Settings) -> None:
    async with Client(build_server(settings, client=FakeBluesky())) as client:
        result = await client.call_tool("publish_post", {"preview_id": "0" * 64})
    assert result.is_error


def test_unwritable_audit_log_is_a_config_error(settings: Settings, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    configured = settings.model_copy(
        update={"mode": Mode.WRITE, "audit_log": blocker / "audit.jsonl"}
    )
    with pytest.raises(ConfigError, match="BLUESKY_AUDIT_LOG: cannot write"):
        build_server(configured, client=FakeBluesky())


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
