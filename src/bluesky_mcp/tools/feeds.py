"""The ``feeds`` toolset: custom feeds, trending topics and bookmarks.

Bookmarks are private (no public record), so adding and removing them is
audited but does not spend the write budget.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer, Resolve
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.models import FeedsResult, PostsResult, StrongRef, TrendsResult, WriteResult
from bluesky_mcp.params import DEFAULT_LIMIT, Cursor, Limit, Verbosity
from bluesky_mcp.refs import FEED, parse_record
from bluesky_mcp.tools.common import resolve_post_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.tools.read import READ_ONLY, PostArg, visible
from bluesky_mcp.tools.writekit import (
    REQUIRES_USER,
    Answer,
    Ask,
    NotAsked,
    WriteKit,
    write_annotations,
)

MAX_TRENDS = 25

FeedArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="bsky.app feed URL (https://bsky.app/profile/<handle>/feed/<id>) or AT-URI.",
    ),
]


def register_feed_tools(  # noqa: PLR0915
    server: MCPServer, client: BlueskyClient, kit: WriteKit | None
) -> None:
    """Register the feed tools; bookmark writes only with a ``kit`` (write mode)."""

    @server.tool(title="Get feed", annotations=READ_ONLY)
    async def get_feed(
        feed: FeedArg,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, PostsResult]:
        """Read the posts of a custom feed, such as Discover or a topic feed."""
        with translate_errors():
            ref = parse_record(feed, FEED)
            if not ref.is_resolved:
                ref = ref.with_repo(await client.resolve_handle(ref.repo))
            page = await client.get_feed(ref.at_uri(), limit=limit, cursor=cursor)
            result = page.model_copy(update={"items": [visible(p, verbosity) for p in page.items]})
            return tool_result(result, render.posts(result, empty="No posts in this feed."))

    @server.tool(title="Search feeds", annotations=READ_ONLY)
    async def search_feeds(
        query: Annotated[
            str | None,
            Field(max_length=200, description="Words in the feed name or description."),
        ] = None,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, FeedsResult]:
        """Find custom feeds by topic; without a query, list popular feeds."""
        with translate_errors():
            result = await client.search_feeds(query or None, limit=limit, cursor=cursor)
            return tool_result(result, render.feeds(result, empty="No feeds found."))

    @server.tool(title="Get saved feeds", annotations=READ_ONLY)
    async def get_saved_feeds() -> Annotated[CallToolResult, FeedsResult]:
        """List the custom feeds you saved or pinned in Bluesky."""
        with translate_errors():
            result = await client.get_saved_feeds()
            return tool_result(result, render.feeds(result, empty="You have no saved feeds."))

    @server.tool(title="Get trending topics", annotations=READ_ONLY)
    async def get_trending_topics(
        limit: Annotated[
            int, Field(ge=1, le=MAX_TRENDS, description="How many topics (1-25).")
        ] = 10,
    ) -> Annotated[CallToolResult, TrendsResult]:
        """List the topics trending on Bluesky right now."""
        with translate_errors():
            result = await client.get_trends(limit=limit)
            return tool_result(result, render.trends(result))

    @server.tool(title="Get bookmarks", annotations=READ_ONLY)
    async def get_bookmarks(
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, PostsResult]:
        """List the posts you bookmarked (saved), newest first."""
        with translate_errors():
            page = await client.get_bookmarks(limit=limit, cursor=cursor)
            result = page.model_copy(update={"items": [visible(p, verbosity) for p in page.items]})
            return tool_result(result, render.posts(result, empty="You have no bookmarks."))

    if kit is None:
        return
    ask, check, audited, lookup = kit.ask, kit.check, kit.audited, kit.lookup

    async def confirm_bookmark(ctx: Context, post: str) -> Ask:
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or info.bookmarked:
            return NotAsked(reason="not_needed")
        return ask(
            ctx, f"Bookmark this post by @{info.author_handle}?\n{info.url}", dangerous=False
        )

    @server.tool(
        title="Bookmark post",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def bookmark_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_bookmark)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Bookmark (save) a post privately; does nothing if it is already bookmarked."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            if info.bookmarked:
                return kit.result("bookmarked", uri, info.url, changed=False)
            with audited("bookmark_post", uri):
                check(answer, dangerous=False)
                ref = StrongRef(uri=info.uri, cid=info.cid)
                await kit.private_write("bookmark_post", uri, lambda: client.bookmark(ref))
            return kit.result("bookmarked", uri, info.url, changed=True)

    async def confirm_unbookmark(ctx: Context, post: str) -> Ask:
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or not info.bookmarked:
            return NotAsked(reason="not_needed")
        return ask(ctx, f"Remove your bookmark of this post?\n{info.url}", dangerous=False)

    @server.tool(
        title="Remove bookmark",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def unbookmark_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_unbookmark)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Remove a post from your bookmarks; does nothing if it is not bookmarked."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            if not info.bookmarked:
                return kit.result("unbookmarked", uri, info.url, changed=False)
            with audited("unbookmark_post", uri):
                check(answer, dangerous=False)
                await kit.private_write("unbookmark_post", uri, lambda: client.unbookmark(uri))
            return kit.result("unbookmarked", uri, info.url, changed=True)
