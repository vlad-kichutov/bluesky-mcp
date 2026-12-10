"""MCP resources through the in-memory client, in both protocol modes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import TextResourceContents

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.safety import AuditLog, PreviewStore, WriteBudget, WriteSafety
from bluesky_mcp.server import build_server
from tests.fakes import ME, FakeBluesky, profile

MODES = ["auto", "legacy"]


def server(
    settings: Settings, mode: Mode, tmp_path: Path, fake: FakeBluesky | None = None
) -> tuple[MCPServer, WriteSafety]:
    fake = fake or FakeBluesky()
    fake.profiles["me"] = profile("me", followers_count=7)
    safety = WriteSafety(
        previews=PreviewStore(), budget=WriteBudget(3), audit=AuditLog(tmp_path / "a.jsonl")
    )
    configured = settings.model_copy(
        update={"mode": mode, "toolsets": frozenset({Toolset.CORE, Toolset.FEEDS})}
    )
    return build_server(configured, client=fake, safety=safety), safety


async def read(c: Client, uri: str) -> str:
    result = await c.read_resource(uri)
    (content,) = result.contents
    assert isinstance(content, TextResourceContents)
    return content.text


@pytest.mark.parametrize("protocol", MODES)
async def test_resources_per_mode(settings: Settings, tmp_path: Path, protocol: str) -> None:
    for mode, expected in (
        (Mode.READ_ONLY, {"bluesky://guide", "bluesky://me"}),
        (Mode.WRITE, {"bluesky://budget", "bluesky://guide", "bluesky://me"}),
    ):
        srv, _ = server(settings, mode, tmp_path)
        async with Client(srv, mode=protocol) as c:
            listed = (await c.list_resources()).resources
        assert {str(r.uri) for r in listed} == expected
        assert all(r.description and r.mime_type for r in listed)


@pytest.mark.parametrize("protocol", MODES)
async def test_me(settings: Settings, tmp_path: Path, protocol: str) -> None:
    srv, safety = server(settings, Mode.WRITE, tmp_path)
    safety.budget.reserve(2)
    async with Client(srv, mode=protocol) as c:
        me = json.loads(await read(c, "bluesky://me"))
    assert (me["did"], me["handle"], me["followers"]) == (ME.did, ME.handle, 7)
    assert (me["mode"], me["toolsets"]) == ("write", ["core", "feeds"])
    assert me["budget"]["remaining"] == 1
    text = json.dumps(me).lower()
    assert "password" not in text
    assert settings.app_password is not None
    assert settings.app_password.get_secret_value() not in json.dumps(me)


@pytest.mark.parametrize("protocol", MODES)
async def test_me_read_only_has_no_budget(
    settings: Settings, tmp_path: Path, protocol: str
) -> None:
    srv, _ = server(settings, Mode.READ_ONLY, tmp_path)
    async with Client(srv, mode=protocol) as c:
        me = json.loads(await read(c, "bluesky://me"))
    assert me["budget"] is None
    assert me["confirmation"] == "No writes in read_only mode."


@pytest.mark.parametrize("protocol", MODES)
async def test_me_explains_bluesky_errors(
    settings: Settings, tmp_path: Path, protocol: str
) -> None:
    fake = FakeBluesky()
    srv, _ = server(settings, Mode.READ_ONLY, tmp_path, fake)
    fake.profiles.clear()
    async with Client(srv, mode=protocol) as c:
        with pytest.raises(MCPError, match="Could not read your profile"):
            await c.read_resource("bluesky://me")


@pytest.mark.parametrize("protocol", MODES)
async def test_budget(settings: Settings, tmp_path: Path, protocol: str) -> None:
    srv, safety = server(settings, Mode.FULL, tmp_path)
    async with Client(srv, mode=protocol) as c:
        fresh = json.loads(await read(c, "bluesky://budget"))
        safety.budget.reserve(3)
        spent = json.loads(await read(c, "bluesky://budget"))
    assert fresh == {"per_hour": 3, "remaining": 3, "next_free_at": None}
    assert spent["remaining"] == 0
    assert spent["next_free_at"] is not None


@pytest.mark.parametrize("protocol", MODES)
async def test_guide(settings: Settings, tmp_path: Path, protocol: str) -> None:
    srv, _ = server(settings, Mode.FULL, tmp_path)
    async with Client(srv, mode=protocol) as c:
        text = await read(c, "bluesky://guide")
    assert "**full** mode with the toolsets **core, feeds**" in text
    assert "<untrusted>" in text
    assert text.index("prepare_post") < text.index("publish_post")
