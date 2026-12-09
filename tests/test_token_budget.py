"""Budget for what every conversation pays: tool definitions and server instructions.

Clients send each tool's name, description and input schema to the model on every
turn, so their size is a recurring cost. Unit tests make no network calls, so the
budget is in characters (about 2.3 per token for this JSON); the eval measures
exact tokens with the count_tokens API and reports them in the README.
"""

from __future__ import annotations

import json

import pytest
from mcp import Client

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.server import INSTRUCTIONS, build_server
from tests.fakes import FakeBluesky

CORE_CHAR_BUDGET = 10_000
"""The 13 core tools plus instructions; about 4,300 tokens. Every client pays this."""
TOOLSET_CHAR_BUDGET: dict[Toolset, int] = {
    Toolset.SOCIAL: 5_000,
    Toolset.FEEDS: 3_500,
    Toolset.LISTS: 4_000,
    Toolset.ANALYTICS: 1_500,
    Toolset.DM: 2_500,
}
"""What turning on each extra toolset adds, tools plus its line of instructions."""
TOOL_CHAR_BUDGET = 1_800
"""Any single tool, except the ones below."""
LARGE_TOOLS = {"prepare_post": 2_800}
"""prepare_post carries attachments, reply and quote settings: about 1,200 tokens."""


async def model_visible_tools(
    settings: Settings, toolsets: frozenset[Toolset] = frozenset({Toolset.CORE})
) -> tuple[dict[str, str], str]:
    """Each tool as a client sends it to the model, serialized as JSON, and the
    server instructions."""
    full = settings.model_copy(update={"mode": Mode.FULL, "toolsets": toolsets})
    server = build_server(full, client=FakeBluesky())
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    rendered = {
        t.name: json.dumps(
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        )
        for t in tools
    }
    return rendered, server.instructions or ""


def size(tools: dict[str, str], instructions: str) -> int:
    return sum(map(len, tools.values())) + len(instructions)


async def test_tool_definitions_fit_the_budget(settings: Settings) -> None:
    tools, _ = await model_visible_tools(settings, frozenset(Toolset))
    for name, rendered in tools.items():
        budget = LARGE_TOOLS.get(name, TOOL_CHAR_BUDGET)
        assert len(rendered) <= budget, f"{name}: {len(rendered)} characters"


async def test_core_fits_the_budget(settings: Settings) -> None:
    tools, instructions = await model_visible_tools(settings)
    assert instructions == INSTRUCTIONS
    total = size(tools, instructions)
    assert total <= CORE_CHAR_BUDGET, f"core tools + instructions: {total} characters"


@pytest.mark.parametrize("toolset", sorted(TOOLSET_CHAR_BUDGET), ids=str)
async def test_each_toolset_fits_its_budget(settings: Settings, toolset: Toolset) -> None:
    core = size(*await model_visible_tools(settings))
    with_set = size(*await model_visible_tools(settings, frozenset({Toolset.CORE, toolset})))
    added = with_set - core
    assert added <= TOOLSET_CHAR_BUDGET[toolset], f"{toolset}: adds {added} characters"
