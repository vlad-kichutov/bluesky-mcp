"""catch_up: one bounded "what did I miss" summary (scenario S1). Read-only, core.

It reads notifications and the home timeline back to ``since`` (bounded by
MAX_PAGES each) and returns counts plus a few items, so the answer stays small
however busy the period was. Detail is one call away: find_unanswered_mentions,
get_notifications and get_timeline.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from collections import Counter
from datetime import datetime
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.models import CatchUpResult, Post, PostReaction
from bluesky_mcp.params import MAX_LIMIT, parse_time
from bluesky_mcp.refs import post_web_url
from bluesky_mcp.tools.common import tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.tools.read import (
    READ_ONLY,
    UNANSWERED_REASONS,
    notifications_since,
    replied_to_since,
)

TO_ANSWER = 10
FOLLOWERS = 10
TOP_REACTED = 3
HIGHLIGHTS = 5
TIMELINE_PAGES = 3


def _reactions(p: Post) -> int:
    return p.like_count + p.repost_count + p.reply_count + p.quote_count


def register_catch_up(server: MCPServer, client: BlueskyClient) -> None:
    async def timeline_since(since_dt: datetime) -> tuple[list[Post], bool]:
        items: list[Post] = []
        cursor: str | None = None
        for page_no in range(TIMELINE_PAGES):
            page = await client.get_timeline(limit=MAX_LIMIT, cursor=cursor)
            fresh = [p for p in page.items if p.indexed_at is None or p.indexed_at >= since_dt]
            items += fresh
            cursor = page.next_cursor
            if cursor is None or len(fresh) < len(page.items):
                return items, False
            if page_no == TIMELINE_PAGES - 1:
                return items, True
        return items, False  # pragma: no cover - the loop always returns

    @server.tool(title="Catch up", annotations=READ_ONLY)
    async def catch_up(
        since: Annotated[
            str,
            Field(max_length=64, description="ISO 8601 time or relative period (12h, 24h, 7d)."),
        ] = "24h",
    ) -> Annotated[CallToolResult, CatchUpResult]:
        """Summarize what you missed: mentions to answer, new followers, reactions, top posts."""
        with translate_errors():
            since_dt = parse_time(since, name="since")
            me = await client.me()
            notes, truncated = await notifications_since(client, None, since_dt, me.did)

            asks = [n for n in notes if n.type in UNANSWERED_REASONS]
            replied: set[str] = set()
            if asks:
                replied, more = await replied_to_since(client, me.did, since_dt)
                truncated = truncated or more
            to_answer = [n for n in asks if n.uri not in replied]

            followers = [n.author for n in notes if n.type == "follow"]
            likes = Counter(n.subject_uri for n in notes if n.type == "like" and n.subject_uri)
            reposts = Counter(n.subject_uri for n in notes if n.type == "repost" and n.subject_uri)
            ranked = sorted(set(likes) | set(reposts), key=lambda u: (-(likes[u] + reposts[u]), u))
            top = [
                PostReaction(url=post_web_url(u, me.handle), likes=likes[u], reposts=reposts[u])
                for u in ranked[:TOP_REACTED]
            ]

            timeline, more = await timeline_since(since_dt)
            truncated = truncated or more
            seen: set[str] = set()
            others: list[Post] = []
            for p in sorted(timeline, key=_reactions, reverse=True):
                if p.author.did != me.did and p.uri not in seen:
                    seen.add(p.uri)
                    others.append(p.compact().model_copy(update={"reposted_by": None}))

            result = CatchUpResult(
                since=since_dt,
                to_answer=to_answer[:TO_ANSWER],
                to_answer_total=len(to_answer),
                answered=len(asks) - len(to_answer),
                new_followers=followers[:FOLLOWERS],
                new_followers_total=len(followers),
                likes=sum(likes.values()),
                reposts=sum(reposts.values()),
                top_reacted=top,
                timeline_highlights=others[:HIGHLIGHTS],
                timeline_scanned=len(timeline),
                truncated=truncated,
            )
            return tool_result(result, render.catch_up(result))
