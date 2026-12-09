"""Budget for what every conversation pays: tool definitions and server instructions.

Clients send each tool's name, description and input schema to the model on every
turn, so their size is a recurring cost. Unit tests make no network calls, so the
budget is in characters (about 2.3 per token for this JSON); the eval measures
exact tokens with the count_tokens API and reports them in the README.
"""

from __future__ import annotations

import json

from mcp import Client

from bluesky_mcp.config import Mode, Settings
from bluesky_mcp.server import INSTRUCTIONS, build_server
from tests.fakes import FakeBluesky

TOTAL_CHAR_BUDGET = 10_000
"""All 13 tools plus instructions; about 4,300 tokens."""
TOOL_CHAR_BUDGET = 1_800
"""Any single tool, except the ones below."""
LARGE_TOOLS = {"prepare_post": 2_800}
"""prepare_post carries attachments, reply and quote settings: about 1,200 tokens."""


async def model_visible_tools(settings: Settings) -> dict[str, str]:
    """Each tool as a client sends it to the model, serialized as JSON."""
    full = settings.model_copy(update={"mode": Mode.FULL})
    async with Client(build_server(full, client=FakeBluesky())) as client:
        tools = (await client.list_tools()).tools
    return {
        t.name: json.dumps(
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        )
        for t in tools
    }


async def test_tool_definitions_fit_the_budget(settings: Settings) -> None:
    tools = await model_visible_tools(settings)
    for name, rendered in tools.items():
        budget = LARGE_TOOLS.get(name, TOOL_CHAR_BUDGET)
        assert len(rendered) <= budget, f"{name}: {len(rendered)} characters"
    total = sum(map(len, tools.values())) + len(INSTRUCTIONS)
    assert total <= TOTAL_CHAR_BUDGET, f"tools + instructions: {total} characters"
