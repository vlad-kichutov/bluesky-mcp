"""The ``lists`` toolset: lists of accounts and starter packs.

You can change only your own lists. Lists, list members and deletions are
public records, so every change spends the write budget and is audited.
Removing a member and deleting a list ask the user first.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer, Resolve
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient, NotFoundError
from bluesky_mcp.models import ListInfo, ListResult, ListsResult, StarterPackInfo, WriteResult
from bluesky_mcp.params import DEFAULT_LIMIT, Cursor, Limit
from bluesky_mcp.refs import LIST, STARTER_PACK, record_web_url
from bluesky_mcp.safety import NotAllowedError
from bluesky_mcp.tools.common import resolve_actor_did, resolve_record_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.tools.read import READ_ONLY, ActorArg
from bluesky_mcp.tools.writekit import (
    REQUIRES_USER,
    Answer,
    Ask,
    NotAsked,
    WriteKit,
    write_annotations,
)

LIST_NAME_MAX = 64
LIST_DESCRIPTION_MAX = 300
OWN_LISTS_SCANNED = 100
"""create_list looks for a list of the same name among this many of yours."""


def _ref(what: str, example: str) -> object:
    return Field(
        min_length=1,
        max_length=2048,
        description=f"bsky.app {what} URL ({example}) or AT-URI.",
    )


ListArg = Annotated[str, _ref("list", "https://bsky.app/profile/<handle>/lists/<id>")]
StarterPackArg = Annotated[str, _ref("starter pack", "https://bsky.app/starter-pack/<handle>/<id>")]


def register_list_tools(  # noqa: PLR0915
    server: MCPServer, client: BlueskyClient, kit: WriteKit | None, *, full: bool
) -> None:
    """Register the list tools; writes only with a ``kit``, removals only in ``full``."""

    @server.tool(title="Get lists", annotations=READ_ONLY)
    async def get_lists(
        actor: Annotated[
            str | None,
            Field(max_length=2048, description="Whose lists: handle, DID or URL. Default: you."),
        ] = None,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, ListsResult]:
        """List the lists of accounts that someone made (yours by default)."""
        with translate_errors():
            did = await resolve_actor_did(client, actor) if actor else (await client.me()).did
            result = await client.get_lists(did, limit=limit, cursor=cursor)
            return tool_result(result, render.lists(result))

    @server.tool(title="Get list", annotations=READ_ONLY)
    async def get_list(
        list: ListArg,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, ListResult]:
        """Read a list of accounts: its name, purpose and members."""
        with translate_errors():
            uri = await resolve_record_uri(client, list, LIST)
            result = await client.get_list(uri, limit=limit, cursor=cursor)
            return tool_result(result, render.list_detail(result))

    @server.tool(title="Get starter pack", annotations=READ_ONLY)
    async def get_starter_pack(
        starter_pack: StarterPackArg,
    ) -> Annotated[CallToolResult, StarterPackInfo]:
        """Read a starter pack: the accounts and feeds it recommends."""
        with translate_errors():
            uri = await resolve_record_uri(client, starter_pack, STARTER_PACK)
            result = await client.get_starter_pack(uri)
            return tool_result(result, render.starter_pack(result))

    if kit is None:
        return
    ask, check, audited, lookup = kit.ask, kit.check, kit.audited, kit.lookup

    async def own_list(tool: str, value: str) -> ListInfo:
        """Your list ``value``, or a refusal (audited) if it is someone else's."""
        uri = await resolve_record_uri(client, value, LIST)
        found = (await client.get_list(uri, limit=1, cursor=None)).list
        with audited(tool, uri):
            if found.creator.did != (await client.me()).did:
                raise NotAllowedError("You can change only your own lists.")
        return found

    async def list_or_none(value: str) -> ListInfo | None:
        uri = await lookup(lambda: resolve_record_uri(client, value, LIST))
        page = await lookup(lambda: client.get_list(uri, limit=1, cursor=None)) if uri else None
        return page.list if page else None

    # -- create --

    async def confirm_create(
        ctx: Context, name: str, purpose: str = "curate", description: str | None = None
    ) -> Ask:
        del description
        if not kit.safety.require_confirmation:
            return NotAsked(reason="not_needed")
        kind = "moderation list" if purpose == "mod" else "list"
        return ask(ctx, f"Create a public {kind} named {name!r}?", dangerous=False)

    @server.tool(
        title="Create list",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def create_list(
        name: Annotated[
            str, Field(min_length=1, max_length=LIST_NAME_MAX, description="The list name.")
        ],
        answer: Annotated[Answer, Resolve(confirm_create)],
        purpose: Annotated[
            Literal["curate", "mod"],
            Field(
                description="curate: a list of accounts to follow or read; mod: to mute or block."
            ),
        ] = "curate",
        description: Annotated[
            str | None, Field(max_length=LIST_DESCRIPTION_MAX, description="What it is for.")
        ] = None,
    ) -> Annotated[CallToolResult, WriteResult]:
        """Create a public list of accounts; does nothing if you have one with this name."""
        with translate_errors():
            me = await client.me()
            name = name.strip()
            if not name:
                raise NotAllowedError("The list needs a name.")
            existing = await client.get_lists(me.did, limit=OWN_LISTS_SCANNED, cursor=None)
            for item in existing.items:
                if item.name.untrusted == name and item.purpose == purpose:
                    return kit.result(
                        "list_created", item.uri, item.url, changed=False, record_uri=item.uri
                    )
            with audited("create_list", me.did):
                check(answer, dangerous=False)
                uri = await kit.write_one(
                    "create_list",
                    me.did,
                    lambda: client.create_list(name, description or None, purpose),
                )
            url = record_web_url(uri, LIST, me.handle)
            return kit.result("list_created", uri, url, changed=True, record_uri=uri)

    # -- members --

    async def confirm_add(ctx: Context, list: str, actor: str) -> Ask:
        target = await list_or_none(list)
        if target is None:
            return NotAsked(reason="not_needed")
        moderation = target.purpose == "mod"
        if not (kit.safety.require_confirmation or moderation):
            return NotAsked(reason="not_needed")
        message = f"Add {actor} to your list {target.name.untrusted!r}?\n{target.url}"
        if moderation:
            message += "\n\nThis is a moderation list: everyone who uses it mutes or blocks them."
        return ask(ctx, message, dangerous=moderation)

    @server.tool(
        title="Add to list",
        annotations=write_annotations(destructive=False),
        meta=REQUIRES_USER,
    )
    async def add_to_list(
        list: ListArg,
        actor: ActorArg,
        answer: Annotated[Answer, Resolve(confirm_add)],
    ) -> Annotated[CallToolResult, WriteResult]:
        """Add an account to one of your lists; does nothing if it is already there."""
        with translate_errors():
            target = await own_list("add_to_list", list)
            did = await resolve_actor_did(client, actor)
            existing = await client.find_list_item(target.uri, did)
            if existing:
                return kit.result(
                    "added_to_list", did, target.url, changed=False, record_uri=existing
                )
            with audited("add_to_list", did):
                check(answer, dangerous=target.purpose == "mod")
                item = await kit.write_one(
                    "add_to_list", did, lambda: client.add_to_list(target.uri, did)
                )
            return kit.result("added_to_list", did, target.url, changed=True, record_uri=item)

    if not full:
        return

    async def confirm_remove(ctx: Context, list: str, actor: str) -> Ask:
        target = await list_or_none(list)
        if target is None:
            return NotAsked(reason="not_needed")
        message = f"Remove {actor} from your list {target.name.untrusted!r}?\n{target.url}"
        return ask(ctx, message, dangerous=True)

    @server.tool(
        title="Remove from list",
        annotations=write_annotations(destructive=True),
        meta=REQUIRES_USER,
    )
    async def remove_from_list(
        list: ListArg,
        actor: ActorArg,
        answer: Annotated[Answer, Resolve(confirm_remove)],
    ) -> Annotated[CallToolResult, WriteResult]:
        """Remove an account from one of your lists; does nothing if it is not there."""
        with translate_errors():
            target = await own_list("remove_from_list", list)
            did = await resolve_actor_did(client, actor)
            item = await client.find_list_item(target.uri, did)
            if item is None:
                return kit.result("removed_from_list", did, target.url, changed=False)
            with audited("remove_from_list", did):
                check(answer, dangerous=True)
                await kit.write_one("remove_from_list", did, lambda: client.remove_from_list(item))
            return kit.result("removed_from_list", did, target.url, changed=True)

    async def confirm_delete(ctx: Context, list: str) -> Ask:
        target = await list_or_none(list)
        if target is None:
            return NotAsked(reason="not_needed")
        count = f" and its {target.member_count} members" if target.member_count else ""
        message = f"Delete your list {target.name.untrusted!r}{count} permanently?\n{target.url}"
        return ask(ctx, message, dangerous=True)

    @server.tool(
        title="Delete list",
        annotations=write_annotations(destructive=True),
        meta=REQUIRES_USER,
    )
    async def delete_list(
        list: ListArg,
        answer: Annotated[Answer, Resolve(confirm_delete)],
    ) -> Annotated[CallToolResult, WriteResult]:
        """Delete one of your lists permanently; does nothing if it is already gone."""
        with translate_errors():
            uri = await resolve_record_uri(client, list, LIST)
            try:
                target = await own_list("delete_list", uri)
            except NotFoundError:
                return kit.result("list_deleted", uri, None, changed=False)
            with audited("delete_list", uri):
                check(answer, dangerous=True)
                await kit.write_one("delete_list", uri, lambda: client.delete_list(uri))
            return kit.result("list_deleted", uri, target.url, changed=True)
