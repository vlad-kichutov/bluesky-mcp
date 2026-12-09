"""The ``dm`` toolset: direct messages. Off unless BLUESKY_TOOLSETS names it.

Messages are private and come from people who may try to steer the model, so
every message text is untrusted, and send_message always asks the user: a
client without elicitation cannot send at all. Sending spends the write budget,
because it reaches another person. The app password needs DM access.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer, Resolve
from mcp.types import CallToolResult
from pydantic import Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient, InvalidRequestError
from bluesky_mcp.compose import graphemes, utf8_len
from bluesky_mcp.models import ConversationsResult, MessagesResult, WriteResult
from bluesky_mcp.params import DEFAULT_LIMIT, Cursor, InvalidArgumentError, Limit
from bluesky_mcp.refs import profile_web_url
from bluesky_mcp.safety import NotAllowedError
from bluesky_mcp.tools.common import resolve_actor_did, tool_result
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
from bluesky_mcp.untrusted import strip_invisible

MESSAGE_MAX_GRAPHEMES = 1000
MESSAGE_MAX_BYTES = 10_000
DUPLICATE_WINDOW = timedelta(minutes=10)
"""send_message does not repeat a message you sent to the same person this recently."""
RECENT_CHECKED = 10


def clean_message(text: str) -> str:
    cleaned = strip_invisible(text).strip()
    if not cleaned:
        raise InvalidArgumentError("text: the message is empty.")
    if graphemes(cleaned) > MESSAGE_MAX_GRAPHEMES or utf8_len(cleaned) > MESSAGE_MAX_BYTES:
        raise InvalidArgumentError(
            f"text: too long; a message holds at most {MESSAGE_MAX_GRAPHEMES} characters."
        )
    return cleaned


async def already_sent(client: BlueskyClient, conversation_id: str, text: str) -> bool:
    """True if you sent ``text`` in this conversation in the last few minutes."""
    recent = await client.get_messages(conversation_id, limit=RECENT_CHECKED, cursor=None)
    since = datetime.now(UTC) - DUPLICATE_WINDOW
    return any(
        m.from_me
        and m.text is not None
        and m.text.untrusted == text
        and m.sent_at is not None
        and m.sent_at >= since
        for m in recent.items
    )


def register_dm_tools(server: MCPServer, client: BlueskyClient, kit: WriteKit | None) -> None:
    """Register the DM tools; send_message only with a ``kit`` (write mode)."""

    @server.tool(title="List conversations", annotations=READ_ONLY)
    async def list_conversations(
        limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None
    ) -> Annotated[CallToolResult, ConversationsResult]:
        """List your direct-message conversations, most recent first."""
        with translate_errors():
            result = await client.list_conversations(limit=limit, cursor=cursor)
            return tool_result(result, render.conversations(result))

    @server.tool(title="Get messages", annotations=READ_ONLY)
    async def get_messages(
        conversation_id: Annotated[
            str | None,
            Field(max_length=200, description="From list_conversations."),
        ] = None,
        actor: Annotated[
            str | None,
            Field(max_length=2048, description="Or: the other person (handle, DID or URL)."),
        ] = None,
        limit: Limit = DEFAULT_LIMIT,
        cursor: Cursor = None,
    ) -> Annotated[CallToolResult, MessagesResult]:
        """Read the messages of one conversation, newest first. Does not mark them read."""
        with translate_errors():
            if (conversation_id is None) == (actor is None):
                raise InvalidArgumentError("Give either conversation_id or actor.")
            if actor is None:
                convo_id = conversation_id or ""
            else:
                did = await resolve_actor_did(client, actor)
                found = await client.conversation_with(did, open_new=False)
                if found is None:
                    raise InvalidRequestError("You have no conversation with this account yet.")
                convo_id = found.id
            result = await client.get_messages(convo_id, limit=limit, cursor=cursor)
            return tool_result(result, render.messages(result))

    if kit is None:
        return
    lookup = kit.lookup

    async def confirm_send(ctx: Context, to: str, text: str) -> Ask:
        did = await lookup(lambda: resolve_actor_did(client, to))
        info = await lookup(lambda: client.get_actor_info(did)) if did else None
        try:
            cleaned = clean_message(text)
        except InvalidArgumentError:
            return NotAsked(reason="not_needed")
        if info is None:
            return NotAsked(reason="not_needed")
        message = (
            f"Send this direct message to @{info.handle}?\n{profile_web_url(info.handle)}\n\n"
            + render.quoted(cleaned)
        )
        return kit.ask(ctx, message, dangerous=True, always=True)

    @server.tool(
        title="Send message",
        annotations=write_annotations(destructive=False, idempotent=False),
        meta=REQUIRES_USER,
    )
    async def send_message(
        to: ActorArg,
        text: Annotated[
            str,
            Field(min_length=1, max_length=MESSAGE_MAX_BYTES, description="The message text."),
        ],
        answer: Annotated[Answer, Resolve(confirm_send)],
    ) -> Annotated[CallToolResult, WriteResult]:
        """Send a direct message to an account; the user always confirms it first."""
        with translate_errors():
            did = await resolve_actor_did(client, to)
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            with kit.audited("send_message", did):
                if did == (await client.me()).did:
                    raise NotAllowedError("You cannot message yourself.")
                cleaned = clean_message(text)
            conversation = await client.conversation_with(did, open_new=False)
            if conversation and await already_sent(client, conversation.id, cleaned):
                return kit.result("message_sent", did, url, changed=False)
            with kit.audited("send_message", did):
                kit.check(answer, dangerous=True, always=True)
                if conversation is None:
                    conversation = await client.conversation_with(did, open_new=True)
                if conversation is None:  # pragma: no cover - open_new returns one
                    raise InvalidRequestError("Could not open a conversation.")
                conversation_id = conversation.id
                await kit.write_one(
                    "send_message", did, lambda: client.send_message(conversation_id, cleaned)
                )
            return kit.result("message_sent", did, url, changed=True)
