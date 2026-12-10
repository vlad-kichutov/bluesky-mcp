"""The ``analytics`` toolset: how your posts do. Read-only.

Everything is computed from your author feed and public counts, so the
numbers are as fresh as the Bluesky AppView. Reading is bounded: at most
``MAX_SCANNED`` feed items per call.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import AccountRequiredError, BlueskyClient
from bluesky_mcp.models import Engagement, MyStats, Post, PostStats, TopPost
from bluesky_mcp.tools.common import resolve_post_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.tools.read import READ_ONLY, PostArg

PAGE = 100
MAX_SCANNED = 500
TOP_POSTS = 5
BEST_HOURS = 3
MIN_POSTS_PER_HOUR = 2
"""An hour needs this many posts before its average counts as a best hour."""
BASELINE_POSTS = 50
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def engagement(p: Post) -> Engagement:
    return Engagement(
        likes=p.like_count, reposts=p.repost_count, replies=p.reply_count, quotes=p.quote_count
    )


def posted_at(p: Post) -> datetime | None:
    """When a post was made: the author's claim, or when it was indexed."""
    when = p.created_at or p.indexed_at
    return when.astimezone(UTC) if when else None


def summarize(items: list[Post], *, days: int, now: datetime, complete: bool) -> MyStats:
    """Stats over your feed ``items`` (newest first) from the last ``days`` days."""
    since = now - timedelta(days=days)
    own: list[tuple[Post, datetime]] = []
    reposts = 0
    for p in items:
        if p.reposted_by is not None:
            reposts += 1
            continue
        when = posted_at(p)
        if when is not None and when >= since:
            own.append((p, when))

    received = Engagement()
    by_weekday: Counter[str] = Counter()
    by_hour: Counter[int] = Counter()
    hour_engagement: defaultdict[int, list[int]] = defaultdict(list)
    for p, when in own:
        e = engagement(p)
        received = Engagement(
            likes=received.likes + e.likes,
            reposts=received.reposts + e.reposts,
            replies=received.replies + e.replies,
            quotes=received.quotes + e.quotes,
        )
        by_weekday[WEEKDAYS[when.weekday()]] += 1
        by_hour[when.hour] += 1
        hour_engagement[when.hour].append(e.total)

    ranked = sorted(own, key=lambda pw: engagement(pw[0]).total, reverse=True)
    top = [
        TopPost(url=p.url, text=p.text, created_at=when, engagement=engagement(p))
        for p, when in ranked[:TOP_POSTS]
    ]
    averages = {
        hour: statistics.fmean(totals)
        for hour, totals in hour_engagement.items()
        if len(totals) >= MIN_POSTS_PER_HOUR
    }
    best = sorted(averages, key=lambda h: (-averages[h], h))[:BEST_HOURS]
    replies = sum(p.reply_parent_uri is not None for p, _ in own)
    return MyStats(
        days=days,
        since=since,
        posts=len(own) - replies,
        replies=replies,
        reposts=reposts,
        received=received,
        average_per_post=received.total / len(own) if own else 0.0,
        top_posts=top,
        posts_by_weekday={d: by_weekday[d] for d in WEEKDAYS},
        posts_by_hour={h: by_hour[h] for h in range(24)},
        best_hours=best,
        scanned=len(items),
        complete=complete,
    )


def register_analytics_tools(server: MCPServer, client: BlueskyClient) -> None:
    """Register the analytics tools (all read-only)."""

    async def my_feed(did: str, since: datetime) -> tuple[list[Post], bool]:
        """Your feed back to ``since``; False if the cap stopped the reading first."""
        items: list[Post] = []
        cursor: str | None = None
        while len(items) < MAX_SCANNED:
            page = await client.get_author_feed(
                did, include_replies=True, limit=PAGE, cursor=cursor
            )
            items += page.items
            oldest = [
                when
                for p in page.items
                if p.reposted_by is None and (when := posted_at(p)) is not None
            ]
            cursor = page.next_cursor
            if not cursor or not page.items or (oldest and min(oldest) < since):
                return items, True
        return items, False

    @server.tool(title="Get my stats", annotations=READ_ONLY)
    async def get_my_stats(
        days: Annotated[
            int, Field(ge=1, le=90, description="How many days back to look (1-90).")
        ] = 30,
    ) -> Annotated[CallToolResult, MyStats]:
        """Summarize your posting and its engagement: totals, top posts, best hours."""
        with translate_errors():
            me = await client.me()
            now = datetime.now(UTC)
            items, complete = await my_feed(me.did, now - timedelta(days=days))
            stats = summarize(items, days=days, now=now, complete=complete)
            profile = await client.get_profile(me.did)
            stats = stats.model_copy(
                update={"followers": profile.followers_count, "following": profile.follows_count}
            )
            return tool_result(stats, render.my_stats(stats))

    @server.tool(title="Get post stats", annotations=READ_ONLY)
    async def get_post_stats(post: PostArg) -> Annotated[CallToolResult, PostStats]:
        """Show a post's likes, reposts, replies and quotes, and how it compares."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            found = (await client.get_thread(uri, depth=0, parent_height=0)).thread.post
            e = engagement(found)
            when = posted_at(found)
            age = (datetime.now(UTC) - when).total_seconds() / 3600 if when else None
            stats = PostStats(
                post=found.compact(),
                engagement=e,
                age_hours=round(age, 1) if age is not None else None,
                per_hour=round(e.total / age, 2) if age else None,
            )
            try:
                me = await client.me()
            except AccountRequiredError:  # public mode: no "your posts" to compare with
                me = None
            if me is not None and found.author.did == me.did:
                recent = await client.get_author_feed(
                    me.did, include_replies=False, limit=BASELINE_POSTS, cursor=None
                )
                totals = [
                    engagement(p).total
                    for p in recent.items
                    if p.reposted_by is None and p.uri != found.uri
                ]
                if totals:
                    median = statistics.median(totals)
                    stats = stats.model_copy(
                        update={
                            "your_median": median,
                            "vs_your_median": round(e.total / median, 2) if median else None,
                        }
                    )
            return tool_result(stats, render.post_stats(stats))
