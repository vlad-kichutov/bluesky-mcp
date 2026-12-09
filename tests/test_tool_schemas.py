"""Contract tests for the published tool list: names, descriptions, annotations, schemas.

The full tool list is snapshotted in tests/snapshots/tools.json. A change to any
tool's name, description or schema fails this test until the snapshot is
regenerated on purpose:  UPDATE_SNAPSHOTS=1 uv run pytest tests/test_tool_schemas.py
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from mcp import Client

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.server import build_server
from tests.fakes import FakeBluesky

SNAPSHOT = Path(__file__).parent / "snapshots" / "tools.json"
NAME_RE = re.compile(r"^[a-z]+(_[a-z]+)+$")
DESTRUCTIVE = {
    "unlike_post",
    "unfollow_user",
    "delete_post",
    "unrepost_post",
    "block_user",
    "unblock_user",
    "remove_from_list",
    "delete_list",
}
WRITES = DESTRUCTIVE | {
    "publish_post",
    "like_post",
    "follow_user",
    "repost_post",
    "mute_user",
    "unmute_user",
    "mark_notifications_read",
    "bookmark_post",
    "unbookmark_post",
    "create_list",
    "add_to_list",
    "send_message",
}


async def _tools(settings: Settings) -> list[dict[str, Any]]:
    """All tools: the full mode and every toolset are a superset of the others."""
    full = settings.model_copy(update={"mode": Mode.FULL, "toolsets": frozenset(Toolset)})
    async with Client(build_server(full, client=FakeBluesky())) as client:
        result = await client.list_tools()
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in result.tools]


async def test_tools_snapshot(settings: Settings) -> None:
    tools = await _tools(settings)
    rendered = json.dumps(tools, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_SNAPSHOTS") == "1" or not SNAPSHOT.exists():
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(rendered, encoding="utf-8")
    assert rendered == SNAPSHOT.read_text(encoding="utf-8"), (
        "Tool list changed. If intended, regenerate with UPDATE_SNAPSHOTS=1 (see module docstring)."
    )


async def test_tool_conventions(settings: Settings) -> None:
    for tool in await _tools(settings):
        name = tool["name"]
        assert NAME_RE.fullmatch(name), f"{name}: tool names are verb_noun"
        assert tool.get("title"), f"{name}: missing title"
        description = tool.get("description", "")
        assert description and "\n" not in description, f"{name}: one-line description"
        annotations = tool["annotations"]
        assert annotations["openWorldHint"] is True, name
        if name in WRITES:
            assert annotations["readOnlyHint"] is False, name
            assert "destructiveHint" in annotations, name
            assert "idempotentHint" in annotations, name
            assert tool["_meta"]["anthropic/requiresUserInteraction"] is True, name
        else:
            assert annotations["readOnlyHint"] is True, name
            assert "_meta" not in tool, name
        assert "outputSchema" in tool, f"{name}: structured output"
        for param, schema in tool["inputSchema"]["properties"].items():
            assert schema.get("description"), f"{name}.{param}: missing description"


async def test_untrusted_fields_are_marked_in_output_schemas(settings: Settings) -> None:
    for tool in await _tools(settings):
        defs = tool["outputSchema"].get("$defs", {})
        if "Untrusted" in defs:
            assert defs["Untrusted"]["x-untrusted"] is True
        text = json.dumps(tool["outputSchema"])
        # Third-party text fields must reference the Untrusted type, never plain strings.
        for field in ("display_name", "bio", "text", "title", "description", "video_alt", "url"):
            for match in re.finditer(
                rf'"{field}": \{{"anyOf": \[\{{"\$ref": "#/\$defs/(\w+)"', text
            ):
                assert match.group(1) == "Untrusted", f"{tool['name']}.{field}"


async def test_destructive_hints(settings: Settings) -> None:
    hints = {
        t["name"]: t["annotations"].get("destructiveHint")
        for t in await _tools(settings)
        if t["name"] in WRITES
    }
    assert {name for name, destructive in hints.items() if destructive} == DESTRUCTIVE


async def test_confirmation_parameter_is_not_exposed(settings: Settings) -> None:
    for tool in await _tools(settings):
        assert "answer" not in tool["inputSchema"]["properties"], tool["name"]
