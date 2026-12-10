"""The Bluesky client layer: the only module that talks to ``atproto``.

Tools depend on the ``BlueskyClient`` protocol and our own models, never on
atproto types. This keeps tools testable with a fake client and isolates the
pre-1.0 atproto API in one place.

Session handling: log in once per process (lazily, on the first call), keep the
session in memory only and let atproto refresh it. Bluesky allows only 30
logins per 5 minutes, so we never log in per call; we re-login at most once
when the session turns out to be unusable.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar

from atproto import AsyncClient, client_utils, models
from atproto.exceptions import (
    AtProtocolError,
    BadRequestError,
    InvokeTimeoutError,
    LoginRequiredError,
    NetworkError,
    RateLimitExceededError,
    RequestErrorBase,
    TokenRefreshError,
    UnauthorizedError,
)
from atproto_client.models.blob_ref import BlobRef
from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, StatusCode
from pydantic import SecretStr

from bluesky_mcp.config import DEFAULT_SERVICE, PUBLIC_APPVIEW, Settings
from bluesky_mcp.models import (
    Account,
    AccountsResult,
    ActorInfo,
    Author,
    ContentLabel,
    Conversation,
    ConversationsResult,
    DraftPost,
    Embed,
    EmbedKind,
    Facet,
    FeedInfo,
    FeedsResult,
    FollowListKind,
    Link,
    ListInfo,
    ListPurpose,
    ListResult,
    ListsResult,
    Me,
    Message,
    MessagesResult,
    Notification,
    NotificationsResult,
    Post,
    PostInfo,
    PostsResult,
    Profile,
    QuotedPost,
    ReplyRule,
    SearchResult,
    StarterPackInfo,
    StrongRef,
    ThreadNode,
    ThreadResult,
    Trend,
    TrendsResult,
)
from bluesky_mcp.refs import (
    FEED,
    LIST,
    STARTER_PACK,
    WEB_BASE,
    post_web_url,
    profile_web_url,
    record_web_url,
    rkey_of,
)
from bluesky_mcp.untrusted import (
    ALT_MAX_LEN,
    DESCRIPTION_MAX_LEN,
    TITLE_MAX_LEN,
    Untrusted,
    safe_at_uri,
    safe_langs,
    safe_url,
    untrusted,
)

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)

T = TypeVar("T")

MAX_THREAD_NODES = 200


# --- errors -----------------------------------------------------------------------


class BlueskyError(Exception):
    """Base error of the client layer. Messages are safe to show to the model."""


class AuthError(BlueskyError):
    """Login failed or the session is no longer valid."""


class AccountRequiredError(BlueskyError):
    """Public mode has no account, and this call needs one."""


ACCOUNT_HINT = (
    "This needs a Bluesky account, and the server runs in public mode without one. "
    "To use it, set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD and restart the server."
)


class ScopeError(BlueskyError):
    """The app password lacks a permission this call needs, such as DMs."""


DM_HINT = (
    'Direct messages need an app password created with "Allow access to your '
    'direct messages" turned on (bsky.app: Settings > Privacy and security > App '
    "passwords). Put it in BLUESKY_APP_PASSWORD and restart the server."
)


class NotFoundError(BlueskyError):
    """The requested post or account does not exist (or is not visible)."""


class RateLimitedError(BlueskyError):
    """Bluesky rate limit hit and the wait would be too long."""

    def __init__(self, message: str, retry_at: datetime | None) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class InvalidRequestError(BlueskyError):
    """Bluesky rejected the request parameters."""


class UpstreamError(BlueskyError):
    """Bluesky is unreachable or returned an unexpected error."""


# --- interface --------------------------------------------------------------------


class BlueskyClient(Protocol):
    """Everything the tools need from Bluesky. Implemented by ``AtprotoBlueskyClient``."""

    async def me(self) -> Me: ...

    async def resolve_handle(self, handle: str) -> str: ...

    async def list_notifications(
        self, *, reasons: list[str] | None, limit: int, cursor: str | None
    ) -> NotificationsResult: ...

    async def get_timeline(self, *, limit: int, cursor: str | None) -> PostsResult: ...

    async def search_posts(
        self,
        *,
        query: str,
        author: str | None,
        lang: str | None,
        since: str | None,
        until: str | None,
        domain: str | None,
        sort: str,
        limit: int,
        cursor: str | None,
    ) -> SearchResult: ...

    async def get_thread(self, uri: str, *, depth: int, parent_height: int) -> ThreadResult: ...

    async def get_profile(self, actor: str) -> Profile: ...

    async def get_author_feed(
        self, actor: str, *, include_replies: bool, limit: int, cursor: str | None
    ) -> PostsResult: ...

    # -- writing --

    async def get_post_info(self, uri: str) -> PostInfo: ...

    async def get_own_post(self, uri: str) -> PostInfo: ...

    async def get_actor_info(self, actor: str) -> ActorInfo: ...

    async def create_post(
        self,
        post: DraftPost,
        *,
        reply_root: StrongRef | None,
        reply_parent: StrongRef | None,
        quote: StrongRef | None,
        langs: list[str] | None,
        labels: list[ContentLabel] | None = None,
        reply_rules: list[ReplyRule] | None = None,
        allow_quotes: bool = True,
        media: Mapping[str, bytes] | None = None,
    ) -> StrongRef:
        """Write one post, with its thread gate and post gate in the same commit.

        ``media`` maps the ``sha256`` of each attachment (image, video, card
        thumbnail) to the bytes to upload. ``reply_rules`` applies only to a new
        thread (no ``reply_parent``).
        """
        ...

    async def like(self, post: StrongRef) -> str: ...

    async def unlike(self, like_uri: str) -> None: ...

    async def follow(self, did: str) -> str: ...

    async def unfollow(self, follow_uri: str) -> None: ...

    async def delete_post(self, uri: str) -> None: ...

    # -- social --

    async def get_follow_list(
        self, actor: str, *, which: FollowListKind, limit: int, cursor: str | None
    ) -> AccountsResult: ...

    async def get_likes(self, uri: str, *, limit: int, cursor: str | None) -> AccountsResult: ...

    async def get_reposted_by(
        self, uri: str, *, limit: int, cursor: str | None
    ) -> AccountsResult: ...

    async def get_quotes(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult: ...

    async def search_users(
        self, query: str, *, limit: int, cursor: str | None
    ) -> AccountsResult: ...

    async def get_suggested_users(self, actor: str | None, *, limit: int) -> AccountsResult:
        """Suggestions for you, or accounts similar to ``actor`` (a DID)."""
        ...

    async def repost(self, post: StrongRef) -> str: ...

    async def unrepost(self, repost_uri: str) -> None: ...

    async def mute(self, did: str) -> None: ...

    async def unmute(self, did: str) -> None: ...

    async def block(self, did: str) -> str: ...

    async def unblock(self, block_uri: str) -> None: ...

    async def mark_notifications_read(self) -> None: ...

    # -- feeds --

    async def get_feed(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult: ...

    async def search_feeds(
        self, query: str | None, *, limit: int, cursor: str | None
    ) -> FeedsResult:
        """Feeds matching ``query``, or popular feeds without one."""
        ...

    async def get_saved_feeds(self) -> FeedsResult: ...

    async def get_trends(self, *, limit: int) -> TrendsResult: ...

    async def get_bookmarks(self, *, limit: int, cursor: str | None) -> PostsResult: ...

    async def bookmark(self, post: StrongRef) -> None: ...

    async def unbookmark(self, uri: str) -> None: ...

    # -- lists --

    async def get_lists(self, actor: str, *, limit: int, cursor: str | None) -> ListsResult: ...

    async def get_list(self, uri: str, *, limit: int, cursor: str | None) -> ListResult: ...

    async def get_starter_pack(self, uri: str) -> StarterPackInfo: ...

    async def find_list_item(self, list_uri: str, did: str) -> str | None:
        """AT-URI of the record that puts ``did`` in one of your lists, if any."""
        ...

    async def create_list(self, name: str, description: str | None, purpose: str) -> str: ...

    async def add_to_list(self, list_uri: str, did: str) -> str: ...

    async def remove_from_list(self, item_uri: str) -> None: ...

    async def delete_list(self, uri: str) -> None:
        """Delete one of your lists and the records that put accounts in it."""
        ...

    # -- direct messages: raise ScopeError with DM_HINT without DM access --

    async def list_conversations(
        self, *, limit: int, cursor: str | None
    ) -> ConversationsResult: ...

    async def get_messages(
        self, conversation_id: str, *, limit: int, cursor: str | None
    ) -> MessagesResult: ...

    async def conversation_with(self, did: str, *, open_new: bool) -> Conversation | None:
        """Your one-to-one conversation with ``did``. If there is none: None, or with
        ``open_new`` a new, empty one.

        Raises:
            InvalidRequestError: opening one, if they do not accept messages from you.
        """
        ...

    async def send_message(self, conversation_id: str, text: str) -> Message: ...


# --- implementation ---------------------------------------------------------------

_AUTH_ERROR_CODES = frozenset(
    {"AuthenticationRequired", "ExpiredToken", "InvalidToken", "AuthMissing"}
)
_SCOPE_MESSAGES = frozenset({"bad token scope", "bad token method"})
"""What the PDS says when an app password lacks a permission, such as DM access
("Bad token method" is the answer, seen live, for chat without it)."""
_NOT_FOUND_CODES = frozenset({"NotFound", "RecordNotFound", "ProfileNotFound", "ActorNotFound"})

LOGIN_HINT = (
    "Check BLUESKY_HANDLE and BLUESKY_APP_PASSWORD in the server configuration; "
    "the app password may have been revoked."
)


def _login_error(exc: AtProtocolError) -> BlueskyError:
    """Map a login failure to our error. Never includes the password or response body."""
    if isinstance(exc, RateLimitExceededError):
        return RateLimitedError("Bluesky login rate limit reached. Try again later.", exc.reset_at)
    if isinstance(exc, NetworkError):
        return UpstreamError("Bluesky is unreachable. Try again later.")
    code = _xrpc_error(exc)[0] if isinstance(exc, RequestErrorBase) else ""
    logger.warning("login failed", extra={"error_code": code, "error_type": type(exc).__name__})
    return AuthError(f"Bluesky login failed. {LOGIN_HINT}")


def _unreachable(*, write: bool) -> UpstreamError:
    if write:
        return UpstreamError(
            "Bluesky did not answer. The write may or may not have been applied; "
            "check before retrying."
        )
    return UpstreamError("Bluesky is unreachable. Try again later.")


async def _close_quietly(client: AsyncClient) -> None:
    """Close a client's HTTP pool; closing must never mask the real error."""
    try:
        await client.request.close()
    except Exception:
        logger.debug("failed to close atproto client", exc_info=True)


def _reject_scope(exc: Exception) -> None:
    """Raise ScopeError for an app password without the permission a call needs:
    logging in again cannot help, and would spend one of the few daily logins."""
    if isinstance(exc, RequestErrorBase) and _xrpc_error(exc)[1].lower() in _SCOPE_MESSAGES:
        raise ScopeError("The app password does not allow this action.") from None


def _xrpc_error(exc: RequestErrorBase) -> tuple[str, str]:
    """(error code, message) of an XRPC error response, empty strings if unknown."""
    content: Any = exc.response.content if exc.response is not None else None
    if isinstance(content, dict):
        fields: dict[str, Any] = content  # pyright: ignore[reportUnknownVariableType]
        code: object = fields.get("error")
        message: object = fields.get("message")
    else:
        code = getattr(content, "error", None)
        message = getattr(content, "message", None)
    return (str(code) if code else "", str(message) if message else "")


class AtprotoBlueskyClient:
    """``BlueskyClient`` on top of ``atproto.AsyncClient``."""

    def __init__(
        self,
        handle: str | None,
        app_password: SecretStr | None,
        *,
        service: str = DEFAULT_SERVICE,
        client_factory: Callable[[str], AsyncClient] = AsyncClient,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_rate_limit_wait: float = 30.0,
        retries: int = 2,
    ) -> None:
        if (handle is None) != (app_password is None):
            raise ValueError("give both handle and app_password, or neither for public mode")
        self._handle = handle
        self._password = app_password
        self._service = service
        self._factory = client_factory
        self._sleep = sleep
        self._max_wait = max_rate_limit_wait
        self._retries = retries
        self._client: AsyncClient | None = None
        self._me: Me | None = None
        self._lock = asyncio.Lock()
        self._chat_lock = asyncio.Lock()
        self._chat_proxy: tuple[AsyncClient, AsyncClient] | None = None  # (session, its clone)

    @classmethod
    def from_settings(cls, settings: Settings) -> AtprotoBlueskyClient:
        """The client for ``settings``: logged in to the user's PDS, or public."""
        return cls(settings.handle, settings.app_password, service=settings.service)

    @property
    def public(self) -> bool:
        return self._handle is None

    # -- session --

    async def _login(self) -> AsyncClient:
        with _tracer.start_as_current_span("bluesky login", kind=SpanKind.CLIENT):
            return await self._do_login()

    async def _do_login(self) -> AsyncClient:
        if self._handle is None or self._password is None:
            return self._factory(PUBLIC_APPVIEW)  # public mode: nothing to log in to
        client = self._factory(self._service)
        try:
            profile = await client.login(self._handle, self._password.get_secret_value())
        except AtProtocolError as exc:
            await _close_quietly(client)
            raise _login_error(exc) from None
        except Exception as exc:  # noqa: BLE001 - mapped, never shown raw
            await _close_quietly(client)
            logger.warning("bluesky login failed", extra={"error_type": type(exc).__name__})
            raise _unreachable(write=False) from None
        if profile is None:  # pragma: no cover - login always fetches the profile here
            await _close_quietly(client)
            raise AuthError("Bluesky login returned no profile.")
        self._me = Me(did=profile.did, handle=profile.handle)
        logger.info("logged in", extra={"did": profile.did})
        return client

    async def _session(self, *, stale: AsyncClient | None = None) -> AsyncClient:
        """The logged-in client. Pass ``stale`` to replace a client whose session failed.

        Only the first caller that reports a given stale client logs in again;
        concurrent callers that failed with the same client reuse the new one.
        This keeps parallel calls from spending the 30-logins-per-5-minutes budget.
        """
        async with self._lock:
            if stale is not None and self._client is stale:
                self._client = None
                await _close_quietly(stale)
            if self._client is None:
                self._client = await self._login()
            return self._client

    async def _call(
        self,
        name: str,
        op: Callable[[AsyncClient], Awaitable[T]],
        *,
        retry_network: bool = True,
    ) -> T:
        """Run an API call with login, rate-limit waits, retries and error mapping.

        Each call is one OpenTelemetry client span named ``bluesky <name>``. Its
        attributes say how it went (attempts, rate-limit waits, error type) and
        never carry arguments or content: post text and handles stay out of traces.

        Writes pass ``retry_network=False``: after a network error we cannot tell
        whether Bluesky applied the write, and repeating it could post twice.
        Rate-limit (429) and auth (401) failures are never applied, so those are
        retried for writes too.
        """
        with _tracer.start_as_current_span(
            f"bluesky {name}",
            kind=SpanKind.CLIENT,
            attributes={"bluesky.operation": name, "bluesky.write": not retry_network},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                try:
                    return await self._attempt(op, span, retry_network=retry_network)
                except BlueskyError:
                    raise
                except Exception as exc:  # noqa: BLE001 - mapped, never shown raw
                    # atproto passes some transport errors through unwrapped (a broken
                    # connection, too many redirects). Not retried: a write may have landed.
                    error_type = type(exc).__name__
                    logger.warning("bluesky transport error", extra={"error_type": error_type})
                    raise _unreachable(write=not retry_network) from None
            except BlueskyError as exc:
                span.set_attribute("error.type", type(exc).__name__)
                span.set_status(StatusCode.ERROR)
                raise

    async def _attempt(
        self, op: Callable[[AsyncClient], Awaitable[T]], span: Span, *, retry_network: bool
    ) -> T:
        client = await self._session()
        attempt = 0
        relogged = False
        while True:
            span.set_attribute("bluesky.attempts", attempt + 1)
            try:
                return await op(client)
            except RateLimitExceededError as exc:
                wait = self._rate_limit_wait(exc.reset_at)
                if attempt >= self._retries or wait is None or wait > self._max_wait:
                    when = f" Retry after {exc.reset_at.isoformat()}." if exc.reset_at else ""
                    raise RateLimitedError(
                        f"Bluesky rate limit reached.{when}", exc.reset_at
                    ) from None
                logger.info("rate limited, waiting", extra={"seconds": round(wait, 1)})
                span.add_event("rate_limited", {"bluesky.wait_seconds": round(wait, 1)})
                await self._sleep(wait)
            except (NetworkError, InvokeTimeoutError):
                if not retry_network or attempt >= self._retries:
                    raise _unreachable(write=not retry_network) from None
                await self._sleep(0.5 * 2**attempt)
            except (UnauthorizedError, TokenRefreshError, LoginRequiredError) as exc:
                self._reject_unauthorized(exc)
                if relogged:
                    raise AuthError(f"Bluesky session is not valid. {LOGIN_HINT}") from None
                relogged = True
                client = await self._session(stale=client)
                continue
            except BadRequestError as exc:
                code, message = _xrpc_error(exc)
                _reject_scope(exc)
                if code in _AUTH_ERROR_CODES and not relogged:
                    relogged = True
                    client = await self._session(stale=client)
                    continue
                if code in _AUTH_ERROR_CODES:
                    raise AuthError(f"Bluesky session is not valid. {LOGIN_HINT}") from None
                if code in _NOT_FOUND_CODES or "not found" in message.lower():
                    raise NotFoundError(message or "Not found.") from None
                raise InvalidRequestError(
                    f"Bluesky rejected the request: {code or 'error'}"
                    + (f" ({message})" if message else "")
                ) from None
            except AtProtocolError as exc:
                logger.warning("bluesky error", extra={"error_type": type(exc).__name__})
                raise UpstreamError("Bluesky returned an unexpected error.") from None
            attempt += 1

    def _reject_unauthorized(self, exc: Exception) -> None:
        """Errors that logging in again cannot fix: raise them right away."""
        if self.public:  # the public AppView refuses calls that need an account
            raise AccountRequiredError(ACCOUNT_HINT) from None
        _reject_scope(exc)

    async def aclose(self) -> None:
        """Close the HTTP connection pools. The next call logs in again."""
        async with self._lock:
            if self._client is not None:
                await _close_quietly(self._client)
                self._client = None
        async with self._chat_lock:
            if self._chat_proxy is not None:
                await _close_quietly(self._chat_proxy[1])
                self._chat_proxy = None

    @staticmethod
    def _rate_limit_wait(reset_at: datetime | None) -> float | None:
        if reset_at is None:
            return None
        return max(0.0, (reset_at - datetime.now(UTC)).total_seconds())

    # -- API --

    async def me(self) -> Me:
        if self.public:
            raise AccountRequiredError(ACCOUNT_HINT)
        await self._session()
        assert self._me is not None  # noqa: S101 - set by _login
        return self._me

    async def resolve_handle(self, handle: str) -> str:
        response = await self._call("resolve_handle", lambda c: c.resolve_handle(handle))
        return response.did

    async def list_notifications(
        self, *, reasons: list[str] | None, limit: int, cursor: str | None
    ) -> NotificationsResult:
        params = models.AppBskyNotificationListNotifications.Params(
            limit=limit, cursor=cursor, reasons=reasons
        )
        response = await self._call(
            "list_notifications", lambda c: c.app.bsky.notification.list_notifications(params)
        )
        return NotificationsResult(
            items=[convert_notification(n) for n in response.notifications],
            next_cursor=response.cursor,
        )

    async def get_timeline(self, *, limit: int, cursor: str | None) -> PostsResult:
        response = await self._call(
            "get_timeline", lambda c: c.get_timeline(limit=limit, cursor=cursor)
        )
        return PostsResult(
            items=[convert_feed_item(item) for item in response.feed], next_cursor=response.cursor
        )

    async def search_posts(
        self,
        *,
        query: str,
        author: str | None,
        lang: str | None,
        since: str | None,
        until: str | None,
        domain: str | None,
        sort: str,
        limit: int,
        cursor: str | None,
    ) -> SearchResult:
        params = models.AppBskyFeedSearchPosts.Params(
            q=query,
            author=author,
            lang=lang,
            since=since,
            until=until,
            domain=domain,
            sort=sort,
            limit=limit,
            cursor=cursor,
        )
        response = await self._call("search_posts", lambda c: c.app.bsky.feed.search_posts(params))
        return SearchResult(
            items=[convert_post(p) for p in response.posts],
            next_cursor=response.cursor,
            hits_total=response.hits_total,
        )

    async def get_thread(self, uri: str, *, depth: int, parent_height: int) -> ThreadResult:
        response = await self._call(
            "get_post_thread",
            lambda c: c.get_post_thread(uri, depth=depth, parent_height=parent_height),
        )
        return convert_thread(response.thread)

    async def get_profile(self, actor: str) -> Profile:
        profile = await self._call("get_profile", lambda c: c.get_profile(actor))
        return convert_profile(profile)

    async def get_author_feed(
        self, actor: str, *, include_replies: bool, limit: int, cursor: str | None
    ) -> PostsResult:
        feed_filter = "posts_with_replies" if include_replies else "posts_no_replies"
        response = await self._call(
            "get_author_feed",
            lambda c: c.get_author_feed(actor, filter=feed_filter, limit=limit, cursor=cursor),
        )
        return PostsResult(
            items=[convert_feed_item(item) for item in response.feed], next_cursor=response.cursor
        )

    # -- writing --

    async def get_post_info(self, uri: str) -> PostInfo:
        response = await self._call("get_posts", lambda c: c.get_posts([uri]))
        if not response.posts:
            raise NotFoundError(
                "Post not found: it may have been deleted, or it was published a few "
                "seconds ago and is not indexed yet."
            )
        return convert_post_info(response.posts[0])

    async def get_own_post(self, uri: str) -> PostInfo:
        """One of the user's posts, read from their own repository.

        Unlike ``get_post_info`` (the AppView index, which lags a few seconds),
        this sees a post right after it is published and right after it is gone.
        """
        me = await self.me()
        repo, _, rkey = uri.removeprefix("at://").partition("/app.bsky.feed.post/")
        if repo != me.did or not rkey:
            raise NotFoundError("Not one of your posts.")
        response = await self._call("get_post", lambda c: c.get_post(rkey, profile_identify=me.did))
        value = response.value
        return PostInfo(
            uri=response.uri,
            cid=response.cid or "",
            url=post_web_url(response.uri, me.handle),
            author_did=me.did,
            author_handle=me.handle,
            text=untrusted(value.text),
        )

    async def get_actor_info(self, actor: str) -> ActorInfo:
        p = await self._call("get_profile", lambda c: c.get_profile(actor))
        viewer = p.viewer
        return ActorInfo(
            did=p.did,
            handle=p.handle,
            my_follow_uri=viewer.following if viewer else None,
            muted=bool(viewer and viewer.muted),
            my_block_uri=viewer.blocking if viewer else None,
        )

    async def create_post(
        self,
        post: DraftPost,
        *,
        reply_root: StrongRef | None,
        reply_parent: StrongRef | None,
        quote: StrongRef | None,
        langs: list[str] | None,
        labels: list[ContentLabel] | None = None,
        reply_rules: list[ReplyRule] | None = None,
        allow_quotes: bool = True,
        media: Mapping[str, bytes] | None = None,
    ) -> StrongRef:
        reply_to = None
        if reply_parent is not None:
            reply_to = models.AppBskyFeedPost.ReplyRef(
                parent=_strong_ref(reply_parent), root=_strong_ref(reply_root or reply_parent)
            )
        files = media or {}
        uploaded: dict[str, BlobRef] = {}

        async def blob(sha256: str) -> BlobRef:
            if sha256 not in uploaded:
                data = files[sha256]
                # Blobs are content-addressed, so retrying an upload is safe.
                response = await self._call("upload_blob", lambda c: c.upload_blob(data))
                uploaded[sha256] = response.blob
            return uploaded[sha256]

        attachment = await self._media_embed(post, blob)
        record_embed = models.AppBskyEmbedRecord.Main(record=_strong_ref(quote)) if quote else None
        embed: (
            _MediaEmbed
            | models.AppBskyEmbedRecord.Main
            | models.AppBskyEmbedRecordWithMedia.Main
            | None
        ) = record_embed or attachment
        if record_embed is not None and attachment is not None:
            embed = models.AppBskyEmbedRecordWithMedia.Main(record=record_embed, media=attachment)
        facets = [_atproto_facet(f) for f in post.facets] or None
        self_labels = (
            models.ComAtprotoLabelDefs.SelfLabels(
                values=[models.ComAtprotoLabelDefs.SelfLabel(val=v) for v in labels]
            )
            if labels
            else None
        )
        rkey = new_tid()

        def send(c: AsyncClient) -> Awaitable[models.ComAtprotoRepoApplyWrites.Response]:
            # Not send_post(): it writes langs=["en"] when none are given, which is
            # not what the preview showed (its hash covers the langs written).
            if c.me is None:  # pragma: no cover - set by login
                raise AuthError("not logged in")
            did = c.me.did
            now = c.get_current_time_iso()
            post_uri = f"at://{did}/app.bsky.feed.post/{rkey}"
            writes: list[
                models.ComAtprotoRepoApplyWrites.Create
                | models.ComAtprotoRepoApplyWrites.Update
                | models.ComAtprotoRepoApplyWrites.Delete
            ] = [
                models.ComAtprotoRepoApplyWrites.Create(
                    collection="app.bsky.feed.post",
                    rkey=rkey,
                    value=models.AppBskyFeedPost.Record(
                        created_at=now,
                        text=post.text,
                        reply=reply_to,
                        embed=embed,
                        langs=langs or None,
                        facets=facets,
                        labels=self_labels,
                    ),
                )
            ]
            # Gates go in the same commit as the post: it is never public, even
            # for a moment, without the restrictions the user approved.
            if reply_rules is not None and reply_parent is None:
                writes.append(
                    models.ComAtprotoRepoApplyWrites.Create(
                        collection="app.bsky.feed.threadgate",
                        rkey=rkey,
                        value=models.AppBskyFeedThreadgate.Record(
                            created_at=now, post=post_uri, allow=_thread_rules(reply_rules)
                        ),
                    )
                )
            if not allow_quotes:
                writes.append(
                    models.ComAtprotoRepoApplyWrites.Create(
                        collection="app.bsky.feed.postgate",
                        rkey=rkey,
                        value=models.AppBskyFeedPostgate.Record(
                            created_at=now,
                            post=post_uri,
                            embedding_rules=[models.AppBskyFeedPostgate.DisableRule()],
                        ),
                    )
                )
            return c.com.atproto.repo.apply_writes(
                models.ComAtprotoRepoApplyWrites.Data(repo=did, writes=writes)
            )

        response = await self._call("send_post", send, retry_network=False)
        results = response.results or []
        first = results[0] if results else None
        if not isinstance(first, models.ComAtprotoRepoApplyWrites.CreateResult):
            raise UpstreamError("Bluesky did not return the new post.")  # pragma: no cover
        return StrongRef(uri=first.uri, cid=first.cid)

    @staticmethod
    async def _media_embed(
        post: DraftPost, blob: Callable[[str], Awaitable[BlobRef]]
    ) -> _MediaEmbed | None:
        if post.images:
            return models.AppBskyEmbedImages.Main(
                images=[
                    models.AppBskyEmbedImages.Image(
                        alt=i.alt,
                        image=await blob(i.sha256),
                        aspect_ratio=models.AppBskyEmbedDefs.AspectRatio(
                            width=i.width, height=i.height
                        ),
                    )
                    for i in post.images
                ]
            )
        if post.video is not None:
            return models.AppBskyEmbedVideo.Main(
                video=await blob(post.video.sha256), alt=post.video.alt or None
            )
        if post.link_card is not None:
            card = post.link_card
            thumb = await blob(card.thumb.sha256) if card.thumb else None
            return models.AppBskyEmbedExternal.Main(
                external=models.AppBskyEmbedExternal.External(
                    uri=card.url, title=card.title, description=card.description, thumb=thumb
                )
            )
        return None

    async def like(self, post: StrongRef) -> str:
        response = await self._call(
            "like", lambda c: c.like(post.uri, post.cid), retry_network=False
        )
        return response.uri

    async def unlike(self, like_uri: str) -> None:
        await self._call("unlike", lambda c: c.unlike(like_uri))

    async def follow(self, did: str) -> str:
        response = await self._call("follow", lambda c: c.follow(did), retry_network=False)
        return response.uri

    async def unfollow(self, follow_uri: str) -> None:
        await self._call("unfollow", lambda c: c.unfollow(follow_uri))

    async def delete_post(self, uri: str) -> None:
        await self._call("delete_post", lambda c: c.delete_post(uri))
        # A thread gate or post gate shares the post's record key; remove them too
        # so no orphan records stay behind. Deleting a missing record is a no-op.
        repo, _, rkey = uri.removeprefix("at://").partition("/app.bsky.feed.post/")
        for collection in ("app.bsky.feed.threadgate", "app.bsky.feed.postgate"):
            data = models.ComAtprotoRepoDeleteRecord.Data(
                repo=repo, collection=collection, rkey=rkey
            )
            try:
                await self._call(
                    "delete_gate", lambda c, d=data: c.com.atproto.repo.delete_record(d)
                )
            except BlueskyError as exc:
                logger.warning("gate cleanup failed", extra={"error_type": type(exc).__name__})

    # -- social --

    async def get_follow_list(
        self, actor: str, *, which: FollowListKind, limit: int, cursor: str | None
    ) -> AccountsResult:
        if which == "followers":
            r = await self._call(
                "get_followers", lambda c: c.get_followers(actor, cursor=cursor, limit=limit)
            )
            items = r.followers
        elif which == "following":
            r = await self._call(
                "get_follows", lambda c: c.get_follows(actor, cursor=cursor, limit=limit)
            )
            items = r.follows
        else:
            params = models.AppBskyGraphGetKnownFollowers.Params(
                actor=actor, limit=limit, cursor=cursor
            )
            r = await self._call(
                "get_known_followers", lambda c: c.app.bsky.graph.get_known_followers(params)
            )
            items = r.followers
        return AccountsResult(items=[convert_account(a) for a in items], next_cursor=r.cursor)

    async def get_likes(self, uri: str, *, limit: int, cursor: str | None) -> AccountsResult:
        r = await self._call("get_likes", lambda c: c.get_likes(uri, cursor=cursor, limit=limit))
        return AccountsResult(
            items=[convert_account(like.actor) for like in r.likes], next_cursor=r.cursor
        )

    async def get_reposted_by(self, uri: str, *, limit: int, cursor: str | None) -> AccountsResult:
        r = await self._call(
            "get_reposted_by", lambda c: c.get_reposted_by(uri, cursor=cursor, limit=limit)
        )
        return AccountsResult(
            items=[convert_account(a) for a in r.reposted_by], next_cursor=r.cursor
        )

    async def get_quotes(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult:
        params = models.AppBskyFeedGetQuotes.Params(uri=uri, limit=limit, cursor=cursor)
        r = await self._call("get_quotes", lambda c: c.app.bsky.feed.get_quotes(params))
        return PostsResult(items=[convert_post(p) for p in r.posts], next_cursor=r.cursor)

    async def search_users(self, query: str, *, limit: int, cursor: str | None) -> AccountsResult:
        params = models.AppBskyActorSearchActors.Params(q=query, limit=limit, cursor=cursor)
        r = await self._call("search_actors", lambda c: c.app.bsky.actor.search_actors(params))
        return AccountsResult(items=[convert_account(a) for a in r.actors], next_cursor=r.cursor)

    async def get_suggested_users(self, actor: str | None, *, limit: int) -> AccountsResult:
        if actor is None:
            params = models.AppBskyActorGetSuggestions.Params(limit=limit)
            r = await self._call(
                "get_suggestions", lambda c: c.app.bsky.actor.get_suggestions(params)
            )
            items = r.actors
        else:
            by_actor = models.AppBskyGraphGetSuggestedFollowsByActor.Params(actor=actor)
            s = await self._call(
                "get_suggested_follows_by_actor",
                lambda c: c.app.bsky.graph.get_suggested_follows_by_actor(by_actor),
            )
            items = s.suggestions[:limit]
        return AccountsResult(items=[convert_account(a) for a in items])

    async def repost(self, post: StrongRef) -> str:
        r = await self._call("repost", lambda c: c.repost(post.uri, post.cid), retry_network=False)
        return r.uri

    async def unrepost(self, repost_uri: str) -> None:
        await self._call("unrepost", lambda c: c.unrepost(repost_uri))

    async def mute(self, did: str) -> None:
        await self._call("mute", lambda c: c.mute(did))

    async def unmute(self, did: str) -> None:
        await self._call("unmute", lambda c: c.unmute(did))

    async def block(self, did: str) -> str:
        def send(c: AsyncClient) -> Awaitable[models.AppBskyGraphBlock.CreateRecordResponse]:
            if c.me is None:  # pragma: no cover - set by login
                raise AuthError("not logged in")
            record = models.AppBskyGraphBlock.Record(
                subject=did, created_at=c.get_current_time_iso()
            )
            return c.app.bsky.graph.block.create(c.me.did, record)

        r = await self._call("block", send, retry_network=False)
        return r.uri

    async def unblock(self, block_uri: str) -> None:
        repo, _, rkey = block_uri.removeprefix("at://").partition("/app.bsky.graph.block/")
        await self._call("unblock", lambda c: c.app.bsky.graph.block.delete(repo, rkey))

    async def mark_notifications_read(self) -> None:
        def send(c: AsyncClient) -> Awaitable[bool]:
            data = models.AppBskyNotificationUpdateSeen.Data(seen_at=c.get_current_time_iso())
            return c.app.bsky.notification.update_seen(data)

        await self._call("update_seen", send)

    # -- feeds --

    async def get_feed(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult:
        params = models.AppBskyFeedGetFeed.Params(feed=uri, limit=limit, cursor=cursor)
        r = await self._call("get_feed", lambda c: c.app.bsky.feed.get_feed(params))
        return PostsResult(items=[convert_feed_item(i) for i in r.feed], next_cursor=r.cursor)

    async def search_feeds(
        self, query: str | None, *, limit: int, cursor: str | None
    ) -> FeedsResult:
        params = models.AppBskyUnspeccedGetPopularFeedGenerators.Params(
            query=query, limit=limit, cursor=cursor
        )
        r = await self._call(
            "get_popular_feed_generators",
            lambda c: c.app.bsky.unspecced.get_popular_feed_generators(params),
        )
        return FeedsResult(items=[convert_feed(f) for f in r.feeds], next_cursor=r.cursor)

    async def get_saved_feeds(self) -> FeedsResult:
        prefs = await self._call("get_preferences", lambda c: c.app.bsky.actor.get_preferences())
        uris = [
            item.value
            for pref in prefs.preferences
            if isinstance(pref, models.AppBskyActorDefs.SavedFeedsPrefV2)
            for item in pref.items
            if item.type == "feed"
        ]
        if not uris:
            return FeedsResult(items=[])
        params = models.AppBskyFeedGetFeedGenerators.Params(feeds=uris)
        r = await self._call(
            "get_feed_generators", lambda c: c.app.bsky.feed.get_feed_generators(params)
        )
        return FeedsResult(items=[convert_feed(f) for f in r.feeds])

    async def get_trends(self, *, limit: int) -> TrendsResult:
        params = models.AppBskyUnspeccedGetTrends.Params(limit=limit)
        r = await self._call("get_trends", lambda c: c.app.bsky.unspecced.get_trends(params))
        return TrendsResult(items=[t for t in map(convert_trend, r.trends) if t is not None])

    async def get_bookmarks(self, *, limit: int, cursor: str | None) -> PostsResult:
        params = models.AppBskyBookmarkGetBookmarks.Params(limit=limit, cursor=cursor)
        r = await self._call("get_bookmarks", lambda c: c.app.bsky.bookmark.get_bookmarks(params))
        posts = [
            convert_post(b.item)
            for b in r.bookmarks
            if isinstance(b.item, models.AppBskyFeedDefs.PostView)
        ]
        return PostsResult(items=posts, next_cursor=r.cursor)

    async def bookmark(self, post: StrongRef) -> None:
        data = models.AppBskyBookmarkCreateBookmark.Data(uri=post.uri, cid=post.cid)
        await self._call(
            "create_bookmark",
            lambda c: c.app.bsky.bookmark.create_bookmark(data),
            retry_network=False,
        )

    async def unbookmark(self, uri: str) -> None:
        data = models.AppBskyBookmarkDeleteBookmark.Data(uri=uri)
        await self._call("delete_bookmark", lambda c: c.app.bsky.bookmark.delete_bookmark(data))

    # -- direct messages --

    async def _chat(
        self, name: str, op: Callable[[AsyncClient], Awaitable[T]], *, write: bool = False
    ) -> T:
        """A call to the chat service, through the PDS proxy."""

        async def through_proxy(client: AsyncClient) -> T:
            return await op(await self._chat_client(client))

        try:
            return await self._call(name, through_proxy, retry_network=not write)
        except ScopeError:
            raise ScopeError(DM_HINT) from None

    async def _chat_client(self, client: AsyncClient) -> AsyncClient:
        """The chat-proxy clone of the session client, made once per session.

        A clone opens its own connection pool, so a new clone per call would leave
        one open pool behind every DM call. The clone of a replaced session is
        closed here, and the current one in ``aclose``.
        """
        async with self._chat_lock:
            if self._chat_proxy is not None and self._chat_proxy[0] is client:
                return self._chat_proxy[1]
            if self._chat_proxy is not None:
                await _close_quietly(self._chat_proxy[1])
            proxy = client.with_bsky_chat_proxy()
            self._chat_proxy = (client, proxy)
            return proxy

    async def _my_did(self) -> str:
        return (await self.me()).did

    async def list_conversations(self, *, limit: int, cursor: str | None) -> ConversationsResult:
        params = models.ChatBskyConvoListConvos.Params(limit=limit, cursor=cursor)
        r = await self._chat("chat_list_convos", lambda c: c.chat.bsky.convo.list_convos(params))
        me = await self._my_did()
        return ConversationsResult(
            items=[convert_conversation(v, me) for v in r.convos], next_cursor=r.cursor
        )

    async def get_messages(
        self, conversation_id: str, *, limit: int, cursor: str | None
    ) -> MessagesResult:
        convo_params = models.ChatBskyConvoGetConvo.Params(convo_id=conversation_id)
        convo = await self._chat(
            "chat_get_convo", lambda c: c.chat.bsky.convo.get_convo(convo_params)
        )
        params = models.ChatBskyConvoGetMessages.Params(
            convo_id=conversation_id, limit=limit, cursor=cursor
        )
        r = await self._chat("chat_get_messages", lambda c: c.chat.bsky.convo.get_messages(params))
        me = await self._my_did()
        handles = {m.did: m.handle for m in convo.convo.members}
        return MessagesResult(
            conversation=convert_conversation(convo.convo, me),
            items=[m for m in (convert_message(v, me, handles) for v in r.messages) if m],
            next_cursor=r.cursor,
        )

    async def conversation_with(self, did: str, *, open_new: bool) -> Conversation | None:
        params = models.ChatBskyConvoGetConvoAvailability.Params(members=[did])
        r = await self._chat(
            "chat_get_convo_availability",
            lambda c: c.chat.bsky.convo.get_convo_availability(params),
        )
        me = await self._my_did()
        if r.convo is not None:
            return convert_conversation(r.convo, me)
        if not open_new:
            return None
        if not r.can_chat:
            raise InvalidRequestError("This account does not accept messages from you.")
        open_params = models.ChatBskyConvoGetConvoForMembers.Params(members=[did])
        opened = await self._chat(
            "chat_get_convo_for_members",
            lambda c: c.chat.bsky.convo.get_convo_for_members(open_params),
        )
        return convert_conversation(opened.convo, me)

    async def send_message(self, conversation_id: str, text: str) -> Message:
        links = [_atproto_facet(f) for f in detect_facets(text) if f.type == "link"]
        data = models.ChatBskyConvoSendMessage.Data(
            convo_id=conversation_id,
            message=models.ChatBskyConvoDefs.MessageInput(text=text, facets=links or None),
        )
        sent = await self._chat(
            "chat_send_message", lambda c: c.chat.bsky.convo.send_message(data), write=True
        )
        me = await self._my_did()
        message = convert_message(sent, me, {})
        if message is None:  # pragma: no cover - send_message returns a MessageView
            raise UpstreamError("Bluesky returned an unexpected answer.")
        return message

    # -- lists --

    async def get_lists(self, actor: str, *, limit: int, cursor: str | None) -> ListsResult:
        params = models.AppBskyGraphGetLists.Params(actor=actor, limit=limit, cursor=cursor)
        r = await self._call("get_lists", lambda c: c.app.bsky.graph.get_lists(params))
        return ListsResult(items=[convert_list(v) for v in r.lists], next_cursor=r.cursor)

    async def get_list(self, uri: str, *, limit: int, cursor: str | None) -> ListResult:
        params = models.AppBskyGraphGetList.Params(list=uri, limit=limit, cursor=cursor)
        r = await self._call("get_list", lambda c: c.app.bsky.graph.get_list(params))
        return ListResult(
            list=convert_list(r.list),
            members=[convert_account(i.subject) for i in r.items],
            next_cursor=r.cursor,
        )

    async def get_starter_pack(self, uri: str) -> StarterPackInfo:
        params = models.AppBskyGraphGetStarterPack.Params(starter_pack=uri)
        r = await self._call(
            "get_starter_pack", lambda c: c.app.bsky.graph.get_starter_pack(params)
        )
        return convert_starter_pack(r.starter_pack)

    async def find_list_item(self, list_uri: str, did: str) -> str | None:
        cursor: str | None = None
        for _ in range(MEMBERSHIP_PAGES):
            params = models.AppBskyGraphGetListsWithMembership.Params(
                actor=did, limit=100, cursor=cursor
            )
            r = await self._call(
                "get_lists_with_membership",
                lambda c, p=params: c.app.bsky.graph.get_lists_with_membership(p),
            )
            for entry in r.lists_with_membership:
                if entry.list.uri == list_uri:
                    return entry.list_item.uri if entry.list_item else None
            cursor = r.cursor
            if not cursor:
                break
        return None

    async def create_list(self, name: str, description: str | None, purpose: str) -> str:
        def send(c: AsyncClient) -> Awaitable[models.AppBskyGraphList.CreateRecordResponse]:
            if c.me is None:  # pragma: no cover - set by login
                raise AuthError("not logged in")
            record = models.AppBskyGraphList.Record(
                name=name,
                description=description,
                purpose=f"app.bsky.graph.defs#{purpose}list",
                created_at=c.get_current_time_iso(),
            )
            return c.app.bsky.graph.list.create(c.me.did, record)

        return (await self._call("create_list", send, retry_network=False)).uri

    async def add_to_list(self, list_uri: str, did: str) -> str:
        def send(c: AsyncClient) -> Awaitable[models.AppBskyGraphListitem.CreateRecordResponse]:
            if c.me is None:  # pragma: no cover - set by login
                raise AuthError("not logged in")
            record = models.AppBskyGraphListitem.Record(
                list=list_uri, subject=did, created_at=c.get_current_time_iso()
            )
            return c.app.bsky.graph.listitem.create(c.me.did, record)

        return (await self._call("add_to_list", send, retry_network=False)).uri

    async def remove_from_list(self, item_uri: str) -> None:
        repo, _, rkey = item_uri.removeprefix("at://").partition("/app.bsky.graph.listitem/")
        await self._call("remove_from_list", lambda c: c.app.bsky.graph.listitem.delete(repo, rkey))

    async def delete_list(self, uri: str) -> None:
        repo, _, rkey = uri.removeprefix("at://").partition("/app.bsky.graph.list/")
        items: list[str] = []
        cursor: str | None = None
        while len(items) < MAX_LIST_ITEMS_DELETED:
            params = models.AppBskyGraphGetList.Params(list=uri, limit=100, cursor=cursor)
            r = await self._call("get_list", lambda c, p=params: c.app.bsky.graph.get_list(p))
            items += [i.uri for i in r.items]
            cursor = r.cursor
            if not cursor or not r.items:
                break
        await self._call("delete_list", lambda c: c.app.bsky.graph.list.delete(repo, rkey))
        # Like the Bluesky app, also delete the records that put accounts in the list.
        for start in range(0, len(items), APPLY_WRITES_MAX):
            writes = [
                models.ComAtprotoRepoApplyWrites.Delete(
                    collection="app.bsky.graph.listitem", rkey=rkey_of(item)
                )
                for item in items[start : start + APPLY_WRITES_MAX]
            ]
            data = models.ComAtprotoRepoApplyWrites.Data(repo=repo, writes=list(writes))
            try:
                await self._call(
                    "delete_list_items", lambda c, d=data: c.com.atproto.repo.apply_writes(d)
                )
            except BlueskyError as exc:
                logger.warning("list item cleanup failed", extra={"error_type": type(exc).__name__})


# --- facets -------------------------------------------------------------------------


def detect_facets(text: str) -> list[Facet]:
    """Links, hashtags and mentions in ``text``, with UTF-8 byte offsets.

    Mentions carry the handle as ``value``; the caller resolves it to a DID.
    """
    raw = text.encode("utf-8")

    def facet(kind: str, start: int, end: int, value: str) -> Facet:
        covered = raw[start:end].decode("utf-8", errors="replace")
        return Facet.model_validate(
            {"type": kind, "byte_start": start, "byte_end": end, "text": covered, "value": value}
        )

    found: list[Facet] = []
    for f in client_utils.detect_facets(text):
        start, end = f.index.byte_start, f.index.byte_end
        for feature in f.features:
            if isinstance(feature, models.AppBskyRichtextFacet.Link):
                found.append(facet("link", start, end, feature.uri))
            elif isinstance(feature, models.AppBskyRichtextFacet.Tag):
                found.append(facet("tag", start, end, feature.tag))
    found.extend(
        facet("mention", m.byte_start, m.byte_end, m.handle)
        for m in client_utils.detect_mentions(text)
    )
    return sorted(found, key=lambda f: f.byte_start)


def _atproto_facet(f: Facet) -> models.AppBskyRichtextFacet.Main:
    feature: (
        models.AppBskyRichtextFacet.Link
        | models.AppBskyRichtextFacet.Mention
        | models.AppBskyRichtextFacet.Tag
    )
    if f.type == "link":
        feature = models.AppBskyRichtextFacet.Link(uri=f.value)
    elif f.type == "mention":
        feature = models.AppBskyRichtextFacet.Mention(did=f.value)
    else:
        feature = models.AppBskyRichtextFacet.Tag(tag=f.value)
    return models.AppBskyRichtextFacet.Main(
        index=models.AppBskyRichtextFacet.ByteSlice(byte_start=f.byte_start, byte_end=f.byte_end),
        features=[feature],
    )


def _strong_ref(ref: StrongRef) -> models.ComAtprotoRepoStrongRef.Main:
    return models.ComAtprotoRepoStrongRef.Main(uri=ref.uri, cid=ref.cid)


_MediaEmbed = (
    models.AppBskyEmbedImages.Main
    | models.AppBskyEmbedVideo.Main
    | models.AppBskyEmbedExternal.Main
)


def _thread_rules(rules: list[ReplyRule]) -> list[Any]:
    """Thread gate ``allow`` rules; an empty list means nobody may reply."""
    kinds = {
        "mentioned": models.AppBskyFeedThreadgate.MentionRule,
        "following": models.AppBskyFeedThreadgate.FollowingRule,
        "followers": models.AppBskyFeedThreadgate.FollowerRule,
    }
    return [kinds[r]() for r in rules if r != "nobody"]


_TID_ALPHABET = "234567abcdefghijklmnopqrstuvwxyz"
_last_tid_us = 0


def new_tid() -> str:
    """A record key in the atproto TID format: microseconds since 1970 and a
    random clock id, base32-sortable, strictly increasing within the process."""
    global _last_tid_us  # noqa: PLW0603 - process-wide monotonic clock
    now = max(time.time_ns() // 1000, _last_tid_us + 1)
    _last_tid_us = now
    value = (now << 10) | secrets.randbelow(1024)
    return "".join(_TID_ALPHABET[(value >> (60 - 5 * i)) & 31] for i in range(13))


# --- conversion: atproto models -> our models -------------------------------------


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _web_url(at_uri: str) -> str:
    """bsky.app URL of a post AT-URI, using the DID inside the URI."""
    repo = at_uri.removeprefix("at://").split("/", 1)[0]
    return post_web_url(at_uri, repo)


def convert_author(
    view: models.AppBskyActorDefs.ProfileViewBasic
    | models.AppBskyActorDefs.ProfileView
    | models.AppBskyActorDefs.ProfileViewDetailed,
) -> Author:
    return Author(
        did=view.did,
        handle=view.handle,
        display_name=untrusted(view.display_name),
        url=profile_web_url(view.handle),
    )


def _convert_quote(view: models.AppBskyEmbedRecord.View) -> QuotedPost:
    record = view.record
    if isinstance(record, models.AppBskyEmbedRecord.ViewRecord):
        value = record.value
        text = value.text if isinstance(value, models.AppBskyFeedPost.Record) else None
        created = value.created_at if isinstance(value, models.AppBskyFeedPost.Record) else None
        return QuotedPost(
            uri=safe_at_uri(record.uri) or "",
            url=post_web_url(record.uri, record.author.handle),
            author=convert_author(record.author),
            text=untrusted(text),
            created_at=_dt(created),
        )
    # These URIs come from the quoting post's own record: the author wrote them.
    if isinstance(record, models.AppBskyEmbedRecord.ViewNotFound):
        return QuotedPost(uri=safe_at_uri(record.uri) or "", unavailable="not_found")
    if isinstance(record, models.AppBskyEmbedRecord.ViewBlocked):
        return QuotedPost(uri=safe_at_uri(record.uri) or "", unavailable="blocked")
    if isinstance(record, models.AppBskyEmbedRecord.ViewDetached):
        return QuotedPost(uri=safe_at_uri(record.uri) or "", unavailable="detached")
    # Quoted feed generators, lists, starter packs: show only the URI.
    return QuotedPost(uri=safe_at_uri(str(getattr(record, "uri", ""))) or "")


def _convert_media(media: object) -> tuple[EmbedKind | None, Embed]:
    if isinstance(media, models.AppBskyEmbedImages.View):
        alts = [untrusted(i.alt, ALT_MAX_LEN) for i in media.images]
        return "images", Embed(image_alts=alts)
    if isinstance(media, models.AppBskyEmbedGallery.View):
        alts = [untrusted(getattr(i, "alt", None), ALT_MAX_LEN) for i in media.items]
        return "images", Embed(image_alts=alts)
    if isinstance(media, models.AppBskyEmbedVideo.View):
        return "video", Embed(has_video=True, video_alt=untrusted(media.alt, ALT_MAX_LEN))
    if isinstance(media, models.AppBskyEmbedExternal.View):
        ext = media.external
        link = Link(
            url=untrusted(safe_url(ext.uri)),
            title=untrusted(ext.title, TITLE_MAX_LEN),
            description=untrusted(ext.description, DESCRIPTION_MAX_LEN),
        )
        return "link", Embed(link=link)
    return None, Embed()


def convert_embed(embed: object) -> tuple[EmbedKind | None, Embed | None]:
    if embed is None:
        return None, None
    if isinstance(embed, models.AppBskyEmbedRecord.View):
        return "quote", Embed(quote=_convert_quote(embed))
    if isinstance(embed, models.AppBskyEmbedRecordWithMedia.View):
        _, media = _convert_media(embed.media)
        return "quote_with_media", media.model_copy(update={"quote": _convert_quote(embed.record)})
    kind, media = _convert_media(embed)
    return (kind, media) if kind else (None, None)


def convert_post(
    view: models.AppBskyFeedDefs.PostView, *, reposted_by: Author | None = None
) -> Post:
    record = view.record
    text = created = None
    langs: list[str] | None = None
    parent_uri = root_uri = None
    if isinstance(record, models.AppBskyFeedPost.Record):
        # Record fields are written by the author and not validated on read:
        # keep only values that have the right shape.
        text, created, langs = record.text, record.created_at, safe_langs(record.langs)
        if record.reply is not None:
            parent_uri = safe_at_uri(record.reply.parent.uri)
            root_uri = safe_at_uri(record.reply.root.uri)
    kind, embed = convert_embed(view.embed)
    return Post(
        uri=view.uri,
        url=post_web_url(view.uri, view.author.handle),
        author=convert_author(view.author),
        text=untrusted(text),
        created_at=_dt(created),
        indexed_at=_dt(view.indexed_at),
        reply_count=view.reply_count or 0,
        repost_count=view.repost_count or 0,
        like_count=view.like_count or 0,
        quote_count=view.quote_count or 0,
        reply_parent_uri=parent_uri,
        reply_root_uri=root_uri,
        reposted_by=reposted_by,
        embed_kind=kind,
        cid=view.cid,
        langs=langs,
        embed=embed,
    )


def convert_feed_item(item: models.AppBskyFeedDefs.FeedViewPost) -> Post:
    reason = item.reason
    by = (
        convert_author(reason.by)
        if isinstance(reason, models.AppBskyFeedDefs.ReasonRepost)
        else None
    )
    post = convert_post(item.post, reposted_by=by)
    if isinstance(reason, models.AppBskyFeedDefs.ReasonRepost):
        # In a feed, order by when the repost happened.
        post = post.model_copy(update={"indexed_at": _dt(reason.indexed_at) or post.indexed_at})
    return post


def convert_notification(
    n: models.AppBskyNotificationListNotifications.Notification,
) -> Notification:
    author = convert_author(n.author)
    text = n.record.text if isinstance(n.record, models.AppBskyFeedPost.Record) else None
    if n.reason in ("mention", "reply", "quote"):
        url = post_web_url(n.uri, n.author.handle)
    elif n.reason_subject and "/app.bsky.feed.post/" in n.reason_subject:
        url = _web_url(n.reason_subject)
    else:
        url = author.url
    return Notification(
        type=n.reason,
        author=author,
        at=_dt(n.indexed_at),
        is_read=n.is_read,
        uri=n.uri,
        url=url,
        subject_uri=safe_at_uri(n.reason_subject),
        text=untrusted(text),
    )


def convert_post_info(view: models.AppBskyFeedDefs.PostView) -> PostInfo:
    record = view.record
    text = record.text if isinstance(record, models.AppBskyFeedPost.Record) else None
    root = None
    if isinstance(record, models.AppBskyFeedPost.Record) and record.reply is not None:
        root = StrongRef(uri=record.reply.root.uri, cid=record.reply.root.cid)
    return PostInfo(
        uri=view.uri,
        cid=view.cid,
        url=post_web_url(view.uri, view.author.handle),
        author_did=view.author.did,
        author_handle=view.author.handle,
        text=untrusted(text),
        root=root,
        my_like_uri=view.viewer.like if view.viewer else None,
        my_repost_uri=view.viewer.repost if view.viewer else None,
        bookmarked=bool(view.viewer and view.viewer.bookmarked),
    )


def convert_profile(p: models.AppBskyActorDefs.ProfileViewDetailed) -> Profile:
    viewer = p.viewer
    return Profile(
        did=p.did,
        handle=p.handle,
        url=profile_web_url(p.handle),
        display_name=untrusted(p.display_name),
        bio=untrusted(p.description),
        followers_count=p.followers_count,
        follows_count=p.follows_count,
        posts_count=p.posts_count,
        created_at=_dt(p.created_at),
        you_follow=bool(viewer and viewer.following),
        follows_you=bool(viewer and viewer.followed_by),
        you_block=bool(viewer and viewer.blocking),
        blocks_you=bool(viewer and viewer.blocked_by),
        muted=bool(viewer and viewer.muted),
    )


def convert_feed(view: models.AppBskyFeedDefs.GeneratorView) -> FeedInfo:
    return FeedInfo(
        uri=view.uri,
        url=record_web_url(view.uri, FEED, view.creator.handle),
        name=untrusted(view.display_name, TITLE_MAX_LEN),
        description=untrusted(view.description, DESCRIPTION_MAX_LEN),
        creator=convert_author(view.creator),
        like_count=view.like_count,
    )


MESSAGE_MAX_LEN = 1000


def convert_message(view: object, me: str, handles: dict[str, str]) -> Message | None:
    """A message or a deleted message; None for kinds we do not know."""
    if isinstance(view, models.ChatBskyConvoDefs.MessageView):
        text = untrusted(view.text, MESSAGE_MAX_LEN)
        deleted = False
    elif isinstance(view, models.ChatBskyConvoDefs.DeletedMessageView):
        text, deleted = None, True
    else:
        return None
    sender = view.sender.did
    return Message(
        id=view.id,
        sender=handles.get(sender, sender),
        from_me=sender == me,
        sent_at=_dt(view.sent_at),
        text=text,
        deleted=deleted,
    )


def convert_conversation(view: models.ChatBskyConvoDefs.ConvoView, me: str) -> Conversation:
    handles = {m.did: m.handle for m in view.members}
    others = [
        Author(
            did=m.did,
            handle=m.handle,
            display_name=untrusted(m.display_name),
            url=profile_web_url(m.handle),
        )
        for m in view.members
        if m.did != me
    ]
    return Conversation(
        id=view.id,
        with_accounts=others,
        unread=view.unread_count,
        muted=view.muted,
        is_request=view.status == "request",
        last_message=convert_message(view.last_message, me, handles),
    )


MEMBERSHIP_PAGES = 10
"""Pages of your lists (100 each) searched for a member."""
MAX_LIST_ITEMS_DELETED = 5_000
APPLY_WRITES_MAX = 200


_PURPOSES: dict[str, ListPurpose] = {
    "curatelist": "curate",
    "modlist": "mod",
    "referencelist": "reference",
}


def _purpose(value: object) -> ListPurpose:
    return _PURPOSES.get(str(value).rsplit("#", 1)[-1], "other")


def _name(value: str | None) -> Untrusted:
    return untrusted(value, TITLE_MAX_LEN) or Untrusted(untrusted="(no name)")


def convert_list(view: models.AppBskyGraphDefs.ListView) -> ListInfo:
    return ListInfo(
        uri=view.uri,
        url=record_web_url(view.uri, LIST, view.creator.handle),
        name=_name(view.name),
        description=untrusted(view.description, DESCRIPTION_MAX_LEN),
        purpose=_purpose(view.purpose),
        creator=convert_author(view.creator),
        member_count=view.list_item_count,
    )


def convert_starter_pack(view: models.AppBskyGraphDefs.StarterPackView) -> StarterPackInfo:
    record = view.record
    name = getattr(record, "name", None)
    description = getattr(record, "description", None)
    return StarterPackInfo(
        uri=view.uri,
        url=record_web_url(view.uri, STARTER_PACK, view.creator.handle),
        name=_name(name),
        description=untrusted(description, DESCRIPTION_MAX_LEN),
        creator=convert_author(view.creator),
        list_uri=view.list.uri if view.list else None,
        members_sample=[convert_account(i.subject) for i in view.list_items_sample or []],
        feeds=[convert_feed(f) for f in view.feeds or []],
        joined_this_week=view.joined_week_count,
        joined_all_time=view.joined_all_time_count,
    )


_TREND_LINK_RE = re.compile(r"^/[A-Za-z0-9._:~/-]{1,300}$")


def convert_trend(view: models.AppBskyUnspeccedDefs.TrendView) -> Trend | None:
    topic = untrusted(view.display_name or view.topic, TITLE_MAX_LEN)
    if topic is None:
        return None
    link = view.link if _TREND_LINK_RE.fullmatch(view.link or "") else None
    return Trend(
        topic=topic,
        url=f"{WEB_BASE}{link}" if link else None,
        post_count=view.post_count,
        status=view.status if view.status in ("hot",) else None,
        category=view.category if view.category and view.category.isidentifier() else None,
    )


BIO_MAX_LEN = 300
"""Bio characters shown in account lists (full bios are in get_profile)."""


def convert_account(
    view: models.AppBskyActorDefs.ProfileView | models.AppBskyActorDefs.ProfileViewBasic,
) -> Account:
    viewer = view.viewer
    bio = getattr(view, "description", None)
    return Account(
        did=view.did,
        handle=view.handle,
        url=profile_web_url(view.handle),
        display_name=untrusted(view.display_name),
        bio=untrusted(bio, BIO_MAX_LEN),
        you_follow=bool(viewer and viewer.following),
        follows_you=bool(viewer and viewer.followed_by),
        muted=bool(viewer and viewer.muted),
        you_block=bool(viewer and viewer.blocking),
    )


def convert_thread(thread: object) -> ThreadResult:
    if isinstance(thread, models.AppBskyFeedDefs.NotFoundPost):
        raise NotFoundError("Post not found (it may have been deleted).")
    if isinstance(thread, models.AppBskyFeedDefs.BlockedPost):
        raise NotFoundError("Post is not available: blocked.")
    if not isinstance(thread, models.AppBskyFeedDefs.ThreadViewPost):
        raise UpstreamError("Unexpected thread format from Bluesky.")

    parents: list[Post] = []
    parent = thread.parent
    while isinstance(parent, models.AppBskyFeedDefs.ThreadViewPost):
        parents.append(convert_post(parent.post))
        parent = parent.parent
    parents.reverse()

    budget = [MAX_THREAD_NODES]

    def node(view: models.AppBskyFeedDefs.ThreadViewPost) -> ThreadNode:
        budget[0] -= 1
        replies: list[ThreadNode] = []
        hidden = 0
        for reply in view.replies or []:
            if isinstance(reply, models.AppBskyFeedDefs.ThreadViewPost) and budget[0] > 0:
                replies.append(node(reply))
            else:
                hidden += 1
        # Replies Bluesky did not return because of the depth limit.
        hidden += max(0, (view.post.reply_count or 0) - len(view.replies or []))
        return ThreadNode(post=convert_post(view.post), replies=replies, hidden_replies=hidden)

    return ThreadResult(parents=parents, thread=node(thread))
