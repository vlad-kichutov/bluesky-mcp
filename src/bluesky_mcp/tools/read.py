"""Read-only tools (SPEC section 3.2).

Each tool validates and normalizes its arguments, calls the ``BlueskyClient``
and returns a ``CallToolResult`` with compact text (for the model) plus
``structuredContent`` validated against the result model (for programs).

No ``from __future__ import annotations`` here: the SDK reads the tool
signatures at registration time, and the tools are closures.
"""

from datetime import datetime
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.models import (
    Notification,
    NotificationsResult,
    NotificationType,
    Post,
    PostsResult,
    ProfileResult,
    SearchResult,
    ThreadNode,
    ThreadResult,
    UnansweredMentionsResult,
)
from bluesky_mcp.params import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Cursor,
    InvalidArgumentError,
    Limit,
    TimeArg,
    Verbosity,
    parse_optional_time,
    parse_time,
    to_iso,
)
from bluesky_mcp.refs import parse_actor
from bluesky_mcp.tools.common import resolve_post_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

MAX_PAGES = 5
"""Pages fetched at most when filtering by time (each up to MAX_LIMIT items)."""
UNANSWERED_REASONS = ["mention", "reply", "quote"]

PostArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="bsky.app post URL or AT-URI.",
    ),
]
ActorArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="Handle (alice.bsky.social), DID or bsky.app profile URL.",
    ),
]


def visible(post: Post, verbosity: str) -> Post:
    return post if verbosity == "full" else post.compact()


def _older_than(at: datetime | None, since: datetime | None) -> bool:
    """True only if ``at`` is known and before ``since``; unknown times are kept."""
    return since is not None and at is not None and at < since


async def notifications_since(
    client: BlueskyClient, reasons: list[str] | None, since: datetime, me: str
) -> tuple[list[Notification], bool]:
    """Notifications of ``reasons`` since ``since``, newest first, one per record,
    none by ``me``; True if MAX_PAGES stopped the reading first."""
    found: list[Notification] = []
    seen: set[str] = set()
    cursor: str | None = None
    for page_no in range(MAX_PAGES):
        page = await client.list_notifications(reasons=reasons, limit=MAX_LIMIT, cursor=cursor)
        for n in page.items:
            if _older_than(n.at, since) or n.author.did == me or n.uri in seen:
                continue
            seen.add(n.uri)
            found.append(n)
        cursor = page.next_cursor
        if cursor is None or any(_older_than(n.at, since) for n in page.items):
            return found, False
        if page_no == MAX_PAGES - 1:
            return found, True
    return found, False  # pragma: no cover - the loop always returns


async def replied_to_since(
    client: BlueskyClient, me: str, since: datetime
) -> tuple[set[str], bool]:
    """AT-URIs of the posts ``me`` replied to since ``since``. A reply to a mention is
    newer than the mention, so the author feed back to ``since`` covers them all."""
    replied: set[str] = set()
    cursor: str | None = None
    for page_no in range(MAX_PAGES):
        feed = await client.get_author_feed(
            me, include_replies=True, limit=MAX_LIMIT, cursor=cursor
        )
        replied.update(
            p.reply_parent_uri
            for p in feed.items
            if p.reply_parent_uri and p.author.did == me and p.reposted_by is None
        )
        cursor = feed.next_cursor
        if cursor is None or any(_older_than(p.indexed_at, since) for p in feed.items):
            return replied, False
        if page_no == MAX_PAGES - 1:
            return replied, True
    return replied, False  # pragma: no cover - the loop always returns


def register_read_tools(server: MCPServer, client: BlueskyClient) -> None:  # noqa: PLR0915
    """Register the six read tools on ``server``."""

    @server.tool(title="Get notifications", annotations=READ_ONLY)
    async def get_notifications(
        since: TimeArg = None,
        types: Annotated[
            list[NotificationType] | None,
            Field(description="Only these types; default all."),
        ] = None,
        unread_only: Annotated[bool, Field(description="Only unread notifications.")] = False,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, NotificationsResult]:
        """List your notifications (mentions, replies, quotes, follows, likes, reposts), newest first. Does not mark them read."""  # noqa: E501
        with translate_errors():
            since_dt = parse_optional_time(since, name="since")
            page = await client.list_notifications(
                reasons=list(types) if types else None, limit=limit, cursor=cursor
            )
            items = [
                n
                for n in page.items
                if not _older_than(n.at, since_dt) and not (unread_only and n.is_read)
            ]
            reached_since = any(_older_than(n.at, since_dt) for n in page.items)
            result = NotificationsResult(
                items=items, next_cursor=None if reached_since else page.next_cursor
            )
            return tool_result(result, render.notifications(result))

    @server.tool(title="Find unanswered mentions", annotations=READ_ONLY)
    async def find_unanswered_mentions(
        since: Annotated[
            str,
            Field(max_length=64, description="ISO 8601 time or relative period (30m, 24h, 7d)."),
        ] = "24h",
        limit: Limit = DEFAULT_LIMIT,
    ) -> Annotated[CallToolResult, UnansweredMentionsResult]:
        """Find mentions, replies and quotes of you that you have not replied to yet."""
        with translate_errors():
            since_dt = parse_time(since, name="since")
            me = await client.me()

            candidates, truncated = await notifications_since(
                client, UNANSWERED_REASONS, since_dt, me.did
            )
            replied_to: set[str] = set()
            if candidates:
                replied_to, more = await replied_to_since(client, me.did, since_dt)
                truncated = truncated or more
            unanswered = [n for n in candidates if n.uri not in replied_to]
            result = UnansweredMentionsResult(
                items=unanswered[:limit], checked=len(candidates), truncated=truncated
            )
            return tool_result(result, render.unanswered(result))

    @server.tool(title="Get timeline", annotations=READ_ONLY)
    async def get_timeline(
        since: TimeArg = None,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, PostsResult]:
        """Read your home timeline (posts and reposts from accounts you follow), newest first."""
        with translate_errors():
            since_dt = parse_optional_time(since, name="since")
            items: list[Post] = []
            next_cursor = cursor
            for _ in range(MAX_PAGES if since_dt else 1):
                # Ask only for what is missing, so next_cursor never skips posts.
                page = await client.get_timeline(limit=limit - len(items), cursor=next_cursor)
                fresh = [p for p in page.items if not _older_than(p.indexed_at, since_dt)]
                items.extend(fresh)
                next_cursor = page.next_cursor
                if len(fresh) < len(page.items):
                    next_cursor = None  # reached posts older than `since`
                if next_cursor is None or len(items) >= limit:
                    break
            result = PostsResult(
                items=[visible(p, verbosity) for p in items], next_cursor=next_cursor
            )
            return tool_result(result, render.posts(result, empty="No posts in the timeline."))

    @server.tool(title="Search posts", annotations=READ_ONLY)
    async def search_posts(
        query: Annotated[
            str,
            Field(
                min_length=1,
                max_length=500,
                description='Search query; supports "exact phrase", from:handle, #tag.',
            ),
        ],
        author: Annotated[
            str | None, Field(max_length=2048, description="Only posts by this account.")
        ] = None,
        lang: Annotated[
            str | None,
            Field(pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{1,8})*$", description="Language, e.g. en."),
        ] = None,
        since: TimeArg = None,
        until: TimeArg = None,
        domain: Annotated[
            str | None,
            Field(
                pattern=r"^[a-zA-Z0-9.-]{1,253}$",
                description="Only posts linking to this domain, e.g. github.com.",
            ),
        ] = None,
        sort: Annotated[
            Literal["latest", "top"], Field(description="latest (default) or top.")
        ] = "latest",
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, SearchResult]:
        """Search public posts by text, with optional author, language, date and link-domain filters."""  # noqa: E501
        with translate_errors():
            since_dt = parse_optional_time(since, name="since")
            until_dt = parse_optional_time(until, name="until")
            if since_dt and until_dt and since_dt >= until_dt:
                raise InvalidArgumentError("since must be earlier than until.")
            page = await client.search_posts(
                query=query,
                author=parse_actor(author) if author else None,
                lang=lang.lower() if lang else None,
                since=to_iso(since_dt) if since_dt else None,
                until=to_iso(until_dt) if until_dt else None,
                domain=domain.lower() if domain else None,
                sort=sort,
                limit=limit,
                cursor=cursor,
            )
            result = page.model_copy(update={"items": [visible(p, verbosity) for p in page.items]})
            return tool_result(result, render.search(result))

    @server.tool(title="Get thread", annotations=READ_ONLY)
    async def get_thread(
        post: PostArg,
        depth: Annotated[
            int, Field(ge=0, le=10, description="Levels of replies to include (0-10).")
        ] = 6,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, ThreadResult]:
        """Read a whole thread: the post, its parent chain and replies, as a compact tree."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            result = await client.get_thread(uri, depth=depth, parent_height=20)
            if verbosity != "full":
                result = _compact_thread(result)
            return tool_result(result, render.thread(result))

    @server.tool(title="Get profile", annotations=READ_ONLY)
    async def get_profile(
        actor: ActorArg,
        include_posts: Annotated[
            int, Field(ge=0, le=20, description="Recent posts to include (0-20).")
        ] = 5,
        verbosity: Verbosity = "compact",
    ) -> Annotated[CallToolResult, ProfileResult]:
        """Get an account's profile, follow status in both directions and recent posts."""
        with translate_errors():
            ref = parse_actor(actor)
            profile = await client.get_profile(ref)
            posts: list[Post] = []
            if include_posts:
                feed = await client.get_author_feed(
                    profile.did, include_replies=False, limit=include_posts, cursor=None
                )
                posts = feed.items
            result = ProfileResult(
                profile=profile, recent_posts=[visible(p, verbosity) for p in posts]
            )
            return tool_result(result, render.profile_result(result))


def _compact_thread(result: ThreadResult) -> ThreadResult:
    def compact_node(node: ThreadNode) -> ThreadNode:
        return node.model_copy(
            update={
                "post": node.post.compact(),
                "replies": [compact_node(r) for r in node.replies],
            }
        )

    return ThreadResult(
        parents=[p.compact() for p in result.parents], thread=compact_node(result.thread)
    )
