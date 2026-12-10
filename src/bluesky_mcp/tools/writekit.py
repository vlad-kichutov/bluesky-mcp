"""What every write tool shares: confirmation, the write budget and the audit log.

A write tool takes an ``answer`` parameter resolved by a confirmation resolver
(``Resolve(...)``) that runs before the tool body. The resolver asks the user
through elicitation, or returns ``NotAsked``; the body calls ``check`` right
before writing, because the resolver may have seen an older state.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import Annotated, Any, Literal, TypeVar, cast

from mcp.server.mcpserver import AcceptedElicitation, Context, Elicit, ElicitationResult
from mcp.shared.exceptions import UrlElicitationRequiredError
from mcp.types import CallToolResult, ElicitRequestURLParams, ToolAnnotations
from pydantic import BaseModel, Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import BlueskyClient, BlueskyError
from bluesky_mcp.confirm_page import binding
from bluesky_mcp.models import WriteAction, WriteResult
from bluesky_mcp.params import InvalidArgumentError
from bluesky_mcp.safety import (
    ConfirmationError,
    DeclinedError,
    StateChangedError,
    WriteRefusedError,
    WriteSafety,
)
from bluesky_mcp.tools.common import tool_result
from bluesky_mcp.untrusted import strip_invisible

T = TypeVar("T")

REQUIRES_USER: dict[str, Any] = {"anthropic/requiresUserInteraction": True}
"""Tool ``_meta`` that makes Claude Code ask for permission before every call."""


def write_annotations(*, destructive: bool, idempotent: bool = True) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=False,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=True,
    )


PostArg = Annotated[
    str, Field(min_length=1, max_length=2048, description="bsky.app post URL or AT-URI.")
]
ActorArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="Handle (alice.bsky.social), DID or bsky.app profile URL.",
    ),
]


class Confirmation(BaseModel):
    """What the user is asked. Elicitation schemas must be flat primitives."""

    confirm: bool = Field(
        default=True, title="Confirm", description="Leave checked and accept to go ahead."
    )


class NotAsked(BaseModel):
    """A resolver's answer when it did not ask the user.

    ``not_needed``: no confirmation is due (nothing to do, or a safe write) or the
    resolver could not look the target up; the tool body checks again and refuses
    if it is about to make a write that should have been confirmed.
    ``unsupported``: the client cannot ask; ``url``: it can only open a link (URL
    elicitation). For both, ``question`` is what the confirmation page shows.
    """

    reason: Literal["not_needed", "unsupported", "url"]
    question: str | None = None


Ask = Elicit[Confirmation] | NotAsked
Answer = ElicitationResult[Confirmation]


def client_can_open_url(ctx: Context) -> bool:
    """True if the client declared URL elicitation: it shows the user a link."""
    caps = ctx.client_capabilities
    elicitation = caps.elicitation if caps is not None else None
    return elicitation is not None and elicitation.url is not None


def client_can_elicit(ctx: Context) -> bool:
    """True if the client declared form elicitation (a bare capability counts)."""
    caps = ctx.client_capabilities
    elicitation = caps.elicitation if caps is not None else None
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


class WriteKit:
    """Confirmation, budget and audit for the write tools of one server."""

    def __init__(self, client: BlueskyClient, safety: WriteSafety) -> None:
        self.client = client
        self.safety = safety

    def ask(self, ctx: Context, message: str, *, dangerous: bool, always: bool = False) -> Ask:
        """Ask the user if this write needs it. ``always``: ask even for a safe
        write (direct messages); without elicitation ``check`` then refuses."""
        if not (dangerous or always or self.safety.require_confirmation):
            return NotAsked(reason="not_needed")
        question = strip_invisible(message)
        if client_can_elicit(ctx):
            return Elicit(question, Confirmation)
        if self.safety.page is not None and client_can_open_url(ctx):
            return NotAsked(reason="url", question=question)
        return NotAsked(reason="unsupported", question=question)

    async def check(self, answer: Answer, *, dangerous: bool, always: bool = False) -> None:
        """Raise unless the write may go ahead.

        Call it right before writing: the resolver ran earlier and may have seen an
        older state (the AppView lags), so ``not_needed`` is refused for any write
        that must be confirmed. A client that cannot ask gets the confirmation page
        where it is available (see ``confirm_page``).
        """
        strict = always or self.safety.require_confirmation
        if isinstance(answer, AcceptedElicitation):
            # The resolver may inject NotAsked instead of an elicited Confirmation.
            data = cast(object, answer.data)
            if isinstance(data, NotAsked):
                if (
                    (dangerous or strict)
                    and data.question is not None
                    and data.reason != "not_needed"
                    and await self._confirmed_on_page(data.reason, data.question)
                ):
                    return
                if data.reason in ("unsupported", "url"):
                    if always:
                        raise ConfirmationError(
                            "This action always needs the user's confirmation, but this "
                            "client cannot ask (it does not support elicitation). Nothing "
                            "was written."
                        )
                    if strict:
                        raise ConfirmationError(
                            "BLUESKY_REQUIRE_CONFIRMATION is on, but this client cannot ask "
                            "the user to confirm (it does not support elicitation). "
                            "Nothing was written."
                        )
                    return
                if dangerous or strict:
                    raise StateChangedError(
                        "The target changed while this call was being prepared (Bluesky "
                        "shows changes after a short delay), so the user was not asked. "
                        "Nothing was written. Call the tool again."
                    )
                return
            if isinstance(data, Confirmation) and data.confirm:
                return
        raise DeclinedError(
            "The user did not confirm. Nothing was written. "
            "Do not retry unless the user asks again."
        )

    async def _confirmed_on_page(self, reason: str, question: str) -> bool:
        """Confirm on the local page if this client and server can; False if not.

        Raises ``DeclinedError`` if the user declines or does not answer, and
        ``UrlElicitationRequiredError`` to have the client show the page.
        """
        page = self.safety.page
        if page is None:
            return False
        if reason == "url":
            decision = page.take(question)
            if decision is None:
                url = page.url_for(question)
                raise UrlElicitationRequiredError(
                    [
                        ElicitRequestURLParams(
                            message="Confirm this Bluesky action in your browser.",
                            url=url,
                            elicitation_id=binding(question)[:32],
                        )
                    ],
                    "The user must confirm this in the page the client shows. Call the "
                    "tool again with the same arguments after they answer.",
                )
        elif self.safety.open_page:
            decision = await page.ask(question)
        else:
            return False
        if decision != "confirmed":
            raise DeclinedError(
                "The user did not confirm on the confirmation page (declined, or no "
                "answer in time). Nothing was written. Do not retry unless the user "
                "asks again."
            )
        return True

    @contextmanager
    def audited(self, tool: str, target: str, preview_id: str | None = None) -> Generator[None]:
        """Audit refusals and failures of a write; successes are audited by the caller."""
        audit = self.safety.audit
        try:
            yield
        except DeclinedError:
            audit.record(tool=tool, target=target, preview_id=preview_id, result="declined")
            raise
        except UrlElicitationRequiredError:
            audit.record(
                tool=tool,
                target=target,
                preview_id=preview_id,
                result="refused",
                detail="awaiting confirmation page",
            )
            raise
        except (WriteRefusedError, InvalidArgumentError) as exc:
            audit.record(
                tool=tool,
                target=target,
                preview_id=preview_id,
                result="refused",
                detail=type(exc).__name__,
            )
            raise
        except BaseException as exc:
            # Network errors, bugs, and the client cancelling the call: every
            # attempt that may have reached Bluesky is on record.
            audit.record(
                tool=tool,
                target=target,
                preview_id=preview_id,
                result="error",
                detail=type(exc).__name__,
            )
            raise

    async def write_one(self, tool: str, target: str, op: Callable[[], Awaitable[T]]) -> T:
        """Spend one write from the budget and run ``op``, auditing the outcome."""
        self.safety.budget.reserve(1)
        return await self.private_write(tool, target, op)

    async def private_write(self, tool: str, target: str, op: Callable[[], Awaitable[T]]) -> T:
        """Run ``op`` and audit it, without spending budget: for actions that write
        no public record (mutes, bookmarks, read markers)."""
        result = await op()
        self.safety.audit.record(
            tool=tool,
            target=target,
            result="ok",
            record_uri=result if isinstance(result, str) else None,
        )
        return result

    def result(
        self,
        action: WriteAction,
        target: str,
        url: str | None,
        *,
        changed: bool,
        record_uri: str | None = None,
    ) -> CallToolResult:
        result = WriteResult(
            action=action,
            target=target,
            url=url,
            changed=changed,
            record_uri=record_uri,
            budget_left=self.safety.budget.remaining(),
        )
        return tool_result(result, render.write_result, cap=False)

    @staticmethod
    async def lookup(fn: Callable[[], Awaitable[T]]) -> T | None:
        """Run a resolver's lookup; ``None`` if it fails (the tool body reports it)."""
        try:
            return await fn()
        except (BlueskyError, InvalidArgumentError, WriteRefusedError):
            return None
