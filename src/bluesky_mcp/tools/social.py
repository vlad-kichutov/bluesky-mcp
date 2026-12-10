"""The ``social`` toolset: followers, engagement, people search, reposts, mutes, blocks.

Reads are always registered with the toolset; reposts, mutes and read markers
need the write mode; removing a repost and blocking need the full mode, and the
user is asked first. Mutes and read markers are private (no public record), so
they are audited but do not spend the write budget.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer, Resolve
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.models import (
    AccountsResult,
    ActorInfo,
    EngagementKind,
    EngagementResult,
    FollowListKind,
    StrongRef,
    WriteResult,
)
from bluesky_mcp.params import DEFAULT_LIMIT, Cursor, Limit
from bluesky_mcp.refs import parse_post, post_web_url, profile_web_url
from bluesky_mcp.safety import NotAllowedError
from bluesky_mcp.tools.common import resolve_actor_did, resolve_post_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.tools.read import READ_ONLY, ActorArg, PostArg
from bluesky_mcp.tools.writekit import (
    REQUIRES_USER,
    Answer,
    Ask,
    NotAsked,
    WriteKit,
    write_annotations,
)

MAX_SUGGESTIONS = 50


def register_social_tools(  # noqa: PLR0915
    server: MCPServer, client: BlueskyClient, kit: WriteKit | None, *, full: bool
) -> None:
    """Register the social tools; write tools only with a ``kit`` (write mode)."""

    @server.tool(title="Get followers or follows", annotations=READ_ONLY)
    async def get_followers(
        actor: ActorArg,
        which: Annotated[
            FollowListKind,
            Field(
                description="followers (default), following (accounts it follows), or "
                "known_followers (its followers that you follow)."
            ),
        ] = "followers",
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, AccountsResult]:
        """List an account's followers, the accounts it follows, or followers you know."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            result = await client.get_follow_list(did, which=which, limit=limit, cursor=cursor)
            return tool_result(result, render.accounts)

    @server.tool(title="Get post engagement", annotations=READ_ONLY)
    async def get_post_engagement(
        post: PostArg,
        kind: Annotated[
            EngagementKind, Field(description="likes (default), reposts or quotes.")
        ] = "likes",
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, EngagementResult]:
        """List who liked or reposted a post, or the posts that quote it."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            url = post_web_url(uri, parse_post(uri).repo)
            if kind == "quotes":
                quotes = await client.get_quotes(uri, limit=limit, cursor=cursor)
                result = EngagementResult(
                    kind=kind,
                    post_url=url,
                    posts=[p.compact() for p in quotes.items],
                    next_cursor=quotes.next_cursor,
                )
            else:
                fetch = client.get_likes if kind == "likes" else client.get_reposted_by
                accounts = await fetch(uri, limit=limit, cursor=cursor)
                result = EngagementResult(
                    kind=kind,
                    post_url=url,
                    accounts=accounts.items,
                    next_cursor=accounts.next_cursor,
                )
            return tool_result(result, render.engagement)

    @server.tool(title="Search users", annotations=READ_ONLY)
    async def search_users(
        query: Annotated[
            str,
            Field(min_length=1, max_length=200, description="Name, handle or words in the bio."),
        ],
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, AccountsResult]:
        """Search accounts by name, handle or bio."""
        with translate_errors():
            result = await client.search_users(query, limit=limit, cursor=cursor)
            return tool_result(result, lambda r: render.accounts(r, empty="No accounts found."))

    @server.tool(title="Get suggested users", annotations=READ_ONLY)
    async def get_suggested_users(
        similar_to: Annotated[
            str | None,
            Field(
                max_length=2048,
                description="Suggest accounts similar to this one; omit for suggestions for you.",
            ),
        ] = None,
        limit: Annotated[
            int, Field(ge=1, le=MAX_SUGGESTIONS, description="How many accounts (1-50).")
        ] = DEFAULT_LIMIT,
    ) -> Annotated[CallToolResult, AccountsResult]:
        """Suggest accounts to follow, for you or similar to a given account."""
        with translate_errors():
            did = await resolve_actor_did(client, similar_to) if similar_to else None
            result = await client.get_suggested_users(did, limit=limit)
            return tool_result(result, lambda r: render.accounts(r, empty="No suggestions."))

    if kit is None:
        return
    ask, check, audited, lookup = kit.ask, kit.check, kit.audited, kit.lookup

    async def actor_or_none(actor: str) -> ActorInfo | None:
        did = await lookup(lambda: resolve_actor_did(client, actor))
        return await lookup(lambda: client.get_actor_info(did)) if did else None

    async def not_me(tool: str, did: str, what: str) -> None:
        with audited(tool, did):
            if did == (await client.me()).did:
                raise NotAllowedError(f"You cannot {what} yourself.")

    # -- reposts --

    async def confirm_repost(ctx: Context, post: str) -> Ask:
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or info.my_repost_uri:
            return NotAsked(reason="not_needed")
        message = f"Repost this post by @{info.author_handle}?\n{info.url}"
        return ask(ctx, f"{message}\n\n{render.excerpt(info)}", dangerous=False)

    @server.tool(
        title="Repost post",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def repost_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_repost)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Repost a post to your followers; does nothing if you already reposted it."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            if info.my_repost_uri:
                return kit.result(
                    "reposted", uri, info.url, changed=False, record_uri=info.my_repost_uri
                )
            with audited("repost_post", uri):
                await check(answer, dangerous=False)
                ref = StrongRef(uri=info.uri, cid=info.cid)
                repost_uri = await kit.write_one("repost_post", uri, lambda: client.repost(ref))
            return kit.result("reposted", uri, info.url, changed=True, record_uri=repost_uri)

    # -- mutes and read markers (private) --

    async def confirm_mute(ctx: Context, actor: str) -> Ask:
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        info = await actor_or_none(actor)
        if info is None or info.muted:
            return NotAsked(reason="not_needed")
        return ask(ctx, f"Mute @{info.handle}? Only you will notice.", dangerous=False)

    @server.tool(
        title="Mute user",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def mute_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_mute)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Mute an account: hide its posts from your feeds; it is not told."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            await not_me("mute_user", did, "mute")
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            if info.muted:
                return kit.result("muted", did, url, changed=False)
            with audited("mute_user", did):
                await check(answer, dangerous=False)
                await kit.private_write("mute_user", did, lambda: client.mute(did))
            return kit.result("muted", did, url, changed=True)

    async def confirm_unmute(ctx: Context, actor: str) -> Ask:
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        info = await actor_or_none(actor)
        if info is None or not info.muted:
            return NotAsked(reason="not_needed")
        return ask(ctx, f"Unmute @{info.handle}?", dangerous=False)

    @server.tool(
        title="Unmute user",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def unmute_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_unmute)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Unmute an account; does nothing if it is not muted."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            if not info.muted:
                return kit.result("unmuted", did, url, changed=False)
            with audited("unmute_user", did):
                await check(answer, dangerous=False)
                await kit.private_write("unmute_user", did, lambda: client.unmute(did))
            return kit.result("unmuted", did, url, changed=True)

    async def confirm_mark_read(ctx: Context) -> Ask:
        return ask(ctx, "Mark all your notifications as read?", dangerous=False)

    @server.tool(
        title="Mark notifications read",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def mark_notifications_read(
        answer: Annotated[Answer, Resolve(confirm_mark_read)],
    ) -> Annotated[CallToolResult, WriteResult]:
        """Mark all your notifications as read, as opening them in the app does."""
        with translate_errors():
            with audited("mark_notifications_read", "notifications"):
                await check(answer, dangerous=False)
                await kit.private_write(
                    "mark_notifications_read", "notifications", client.mark_notifications_read
                )
            return kit.result("marked_read", "notifications", None, changed=True)

    if not full:
        return

    # -- destructive or public-facing (full mode only) --

    async def confirm_unrepost(ctx: Context, post: str) -> Ask:
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or not info.my_repost_uri:
            return NotAsked(reason="not_needed")
        message = f"Remove your repost of this post by @{info.author_handle}?\n{info.url}"
        return ask(ctx, f"{message}\n\n{render.excerpt(info)}", dangerous=True)

    @server.tool(
        title="Remove repost",
        annotations=write_annotations(destructive=True),
        meta=REQUIRES_USER,
    )
    async def unrepost_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_unrepost)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Remove your repost of a post; does nothing if you have not reposted it."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            repost_uri = info.my_repost_uri
            if not repost_uri:
                return kit.result("unreposted", uri, info.url, changed=False)
            with audited("unrepost_post", uri):
                await check(answer, dangerous=True)
                await kit.write_one("unrepost_post", uri, lambda: client.unrepost(repost_uri))
            return kit.result("unreposted", uri, info.url, changed=True)

    async def confirm_block(ctx: Context, actor: str) -> Ask:
        info = await actor_or_none(actor)
        if info is None or info.my_block_uri:
            return NotAsked(reason="not_needed")
        message = (
            f"Block @{info.handle}?\n{profile_web_url(info.handle)}\n\n"
            "Blocks are public. You will not see each other's posts, and they cannot "
            "reply to you, mention you or follow you."
        )
        return ask(ctx, message, dangerous=True)

    @server.tool(
        title="Block user",
        annotations=write_annotations(destructive=True),
        meta=REQUIRES_USER,
    )
    async def block_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_block)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Block an account (public): no replies, mentions or follows from it."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            await not_me("block_user", did, "block")
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            if info.my_block_uri:
                return kit.result("blocked", did, url, changed=False, record_uri=info.my_block_uri)
            with audited("block_user", did):
                await check(answer, dangerous=True)
                block_uri = await kit.write_one("block_user", did, lambda: client.block(did))
            return kit.result("blocked", did, url, changed=True, record_uri=block_uri)

    async def confirm_unblock(ctx: Context, actor: str) -> Ask:
        info = await actor_or_none(actor)
        if info is None or not info.my_block_uri:
            return NotAsked(reason="not_needed")
        return ask(ctx, f"Unblock @{info.handle}?\n{profile_web_url(info.handle)}", dangerous=True)

    @server.tool(
        title="Unblock user",
        annotations=write_annotations(destructive=True),
        meta=REQUIRES_USER,
    )
    async def unblock_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_unblock)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Unblock an account; does nothing if you have not blocked it."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            block_uri = info.my_block_uri
            if not block_uri:
                return kit.result("unblocked", did, url, changed=False)
            with audited("unblock_user", did):
                await check(answer, dangerous=True)
                await kit.write_one("unblock_user", did, lambda: client.unblock(block_uri))
            return kit.result("unblocked", did, url, changed=True)
