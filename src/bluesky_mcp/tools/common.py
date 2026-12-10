"""Helpers shared by read and write tools.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from collections.abc import Callable
from typing import TypeVar

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.refs import RecordKind, is_did, parse_actor, parse_post, parse_record
from bluesky_mcp.tools.response_cap import RESPONSE_CAP, fit

M = TypeVar("M", bound=BaseModel)


def tool_result(model: M, render: Callable[[M], str], *, cap: bool = True) -> CallToolResult:
    """Compact text for the model plus structured content for programs.

    Read results over the size cap are cut to fit (see ``response_cap``); write
    results pass ``cap=False``, because the user must see all of what is written.
    """
    model, text = fit(model, render, RESPONSE_CAP.get()) if cap else (model, render(model))
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=model.model_dump(mode="json", exclude_none=True),
    )


async def resolve_post_uri(client: BlueskyClient, value: str) -> str:
    """AT-URI with a DID for a bsky.app URL or AT-URI (resolving a handle if needed)."""
    ref = parse_post(value)
    if ref.is_resolved:
        return ref.at_uri()
    did = await client.resolve_handle(ref.repo)
    return type(ref)(did, ref.rkey).at_uri()


async def resolve_actor_did(client: BlueskyClient, value: str) -> str:
    """DID for a handle, DID or bsky.app profile URL."""
    actor = parse_actor(value)
    return actor if is_did(actor) else await client.resolve_handle(actor)


async def resolve_record_uri(client: BlueskyClient, value: str, kind: RecordKind) -> str:
    """AT-URI with a DID for a bsky.app URL or AT-URI of a feed, list or starter pack."""
    ref = parse_record(value, kind)
    if not ref.is_resolved:
        ref = ref.with_repo(await client.resolve_handle(ref.repo))
    return ref.at_uri()
