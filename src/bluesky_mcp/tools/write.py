"""Write tools (SPEC section 3.3), registered only in the write and full modes.

Safety is enforced here, on the server, whatever the model or client does:

* posts are written only from a stored, one-time ``preview_id`` (``prepare_post``
  -> ``publish_post``), so the model cannot change the content after the preview;
* the user confirms through elicitation where the client supports it (always for
  destructive actions, for every write in strict mode);
* every record counts against an hourly write budget;
* every attempt goes to the audit log.

No ``from __future__ import annotations``: see ``tools/read.py``.
"""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import Annotated, Any, Literal, TypeVar, cast

from mcp.server.mcpserver import (
    AcceptedElicitation,
    Context,
    Elicit,
    ElicitationResult,
    MCPServer,
    Resolve,
)
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from bluesky_mcp import render
from bluesky_mcp.bluesky import (
    BlueskyClient,
    BlueskyError,
    InvalidRequestError,
    NotFoundError,
    detect_facets,
)
from bluesky_mcp.compose import MAX_PARTS, graphemes, split_text, utf8_len
from bluesky_mcp.media import (
    ALT_MAX_GRAPHEMES,
    MAX_IMAGES_PER_POST,
    MediaConfig,
    MediaError,
    MediaFile,
    ProcessedImage,
    load_image,
    load_media,
    load_video,
)
from bluesky_mcp.models import (
    ActorInfo,
    ContentLabel,
    Draft,
    DraftImage,
    DraftLinkCard,
    DraftPost,
    DraftVideo,
    Facet,
    PostInfo,
    PostPreview,
    PreviewPart,
    PublishedPost,
    PublishResult,
    ReplyRule,
    StrongRef,
    WriteAction,
    WriteResult,
)
from bluesky_mcp.params import InvalidArgumentError
from bluesky_mcp.refs import parse_post, post_web_url, profile_web_url
from bluesky_mcp.safety import (
    ConfirmationError,
    DeclinedError,
    NotAllowedError,
    PreviewError,
    StateChangedError,
    WriteRefusedError,
    WriteSafety,
    preview_id_of,
)
from bluesky_mcp.tools.common import resolve_actor_did, resolve_post_uri, tool_result
from bluesky_mcp.tools.errors import translate_errors
from bluesky_mcp.untrusted import strip_invisible

T = TypeVar("T")

REQUIRES_USER: dict[str, Any] = {"anthropic/requiresUserInteraction": True}
PREPARE = ToolAnnotations(read_only_hint=True, open_world_hint=True)
CONFIRM_TEXT_LIMIT = 500
"""Characters of an existing post shown in a confirmation message."""


def _annotations(*, destructive: bool, idempotent: bool) -> ToolAnnotations:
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
LangCode = Annotated[str, Field(pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{1,8})*$")]


# --- attachments ------------------------------------------------------------------

LINK_TITLE_MAX = 300
LINK_DESCRIPTION_MAX = 1000


class MediaArg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024, description="File in BLUESKY_MEDIA_DIR.")
    alt: str = Field(
        default="", max_length=10_000, description="What it shows, for people who cannot see it."
    )
    post: int = Field(default=1, ge=1, le=MAX_PARTS, description="Thread post; 1 is the first.")


class LinkCardArg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=r"^https?://[^\s/]+\S*$", max_length=2048)
    title: str = Field(min_length=1, max_length=2000)
    description: str = Field(default="", max_length=5000)
    thumb: str | None = Field(
        default=None, max_length=1024, description="Image file in BLUESKY_MEDIA_DIR."
    )
    post: int = Field(default=1, ge=1, le=MAX_PARTS, description="Thread post; 1 is the first.")


# --- confirmation -----------------------------------------------------------------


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
    """

    reason: Literal["not_needed", "unsupported"]


Ask = Elicit[Confirmation] | NotAsked
Answer = ElicitationResult[Confirmation]


def client_can_elicit(ctx: Context) -> bool:
    """True if the client declared form elicitation (a bare capability counts)."""
    caps = ctx.client_capabilities
    elicitation = caps.elicitation if caps is not None else None
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _excerpt(info: PostInfo) -> str:
    text = info.text.untrusted if info.text else "(no text)"
    text = text if len(text) <= CONFIRM_TEXT_LIMIT else text[:CONFIRM_TEXT_LIMIT] + "…"
    return render.quoted(text)


def register_write_tools(  # noqa: PLR0915
    server: MCPServer,
    client: BlueskyClient,
    safety: WriteSafety,
    *,
    full: bool,
    media: MediaConfig | None = None,
) -> None:
    """Register the write tools: always the safe ones, the destructive ones if ``full``."""
    media = media or MediaConfig()

    def ask(ctx: Context, message: str, *, dangerous: bool) -> Ask:
        if not (dangerous or safety.require_confirmation):
            return NotAsked(reason="not_needed")
        if not client_can_elicit(ctx):
            return NotAsked(reason="unsupported")
        return Elicit(strip_invisible(message), Confirmation)

    def check(answer: Answer, *, dangerous: bool) -> None:
        """Raise unless the write may go ahead.

        Call it right before writing: the resolver ran earlier and may have seen an
        older state (the AppView lags), so ``not_needed`` is refused for any write
        that must be confirmed.
        """
        if isinstance(answer, AcceptedElicitation):
            # The resolver may inject NotAsked instead of an elicited Confirmation.
            data = cast(object, answer.data)
            if isinstance(data, NotAsked):
                if data.reason == "unsupported":
                    if safety.require_confirmation:
                        raise ConfirmationError(
                            "BLUESKY_REQUIRE_CONFIRMATION is on, but this client cannot ask "
                            "the user to confirm (it does not support elicitation). "
                            "Nothing was written."
                        )
                    return
                if dangerous or safety.require_confirmation:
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

    @contextmanager
    def audited(tool: str, target: str, preview_id: str | None = None) -> Generator[None]:
        """Audit refusals and failures of a write; successes are audited by the caller."""
        try:
            yield
        except DeclinedError:
            safety.audit.record(tool=tool, target=target, preview_id=preview_id, result="declined")
            raise
        except (WriteRefusedError, InvalidArgumentError) as exc:
            safety.audit.record(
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
            safety.audit.record(
                tool=tool,
                target=target,
                preview_id=preview_id,
                result="error",
                detail=type(exc).__name__,
            )
            raise

    async def write_one(tool: str, target: str, op: Callable[[], Awaitable[T]]) -> T:
        """Spend one write from the budget and run ``op``, auditing the outcome."""
        safety.budget.reserve(1)
        result = await op()
        safety.audit.record(
            tool=tool,
            target=target,
            result="ok",
            record_uri=result if isinstance(result, str) else None,
        )
        return result

    def write_result(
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
            budget_left=safety.budget.remaining(),
        )
        return tool_result(result, render.write_result(result))

    async def require_own(uri: str) -> None:
        if parse_post(uri).repo != (await client.me()).did:
            raise NotAllowedError("delete_post can only delete your own posts.")

    async def lookup(fn: Callable[[], Awaitable[T]]) -> T | None:
        """Run a resolver's lookup; ``None`` if it fails (the tool body reports it)."""
        try:
            return await fn()
        except (BlueskyError, InvalidArgumentError, WriteRefusedError):
            return None

    async def own_post_or_none(uri: str) -> PostInfo | None:
        try:
            return await client.get_own_post(uri)
        except NotFoundError:
            return None

    # -- prepare / publish --

    async def build_facets(
        text: str, handles: dict[str, str | None], warnings: list[str]
    ) -> list[Facet]:
        facets: list[Facet] = []
        for facet in detect_facets(text):
            if facet.type != "mention":
                facets.append(facet)
                continue
            handle = facet.value.lower()
            if handle not in handles:
                try:
                    handles[handle] = await client.resolve_handle(handle)
                except (NotFoundError, InvalidRequestError):
                    handles[handle] = None
                    warnings.append(
                        f"@{handle} was not found; it will be plain text, not a mention."
                    )
            did = handles[handle]
            if did is not None:
                facets.append(facet.model_copy(update={"value": did}))
        return facets

    def clean_alt(alt: str, what: str) -> str:
        cleaned = strip_invisible(alt).strip()
        if not cleaned and media.require_alt:
            raise MediaError(
                f"{what} has no alt text. Describe what it shows in alt: people using "
                "screen readers depend on it (BLUESKY_REQUIRE_ALT=false allows posting "
                "without it)."
            )
        if graphemes(cleaned) > ALT_MAX_GRAPHEMES:
            raise MediaError(f"The alt text of {what} is over {ALT_MAX_GRAPHEMES} characters.")
        return cleaned

    async def draft_image(path: str, alt: str | None) -> DraftImage:
        """``alt=None`` for a card thumbnail, which has no alt text."""
        source, image = await asyncio.to_thread(load_image, media, path)
        return _draft_image(source, image, "" if alt is None else clean_alt(alt, repr(source.path)))

    async def draft_card(card: LinkCardArg) -> DraftLinkCard:
        title = strip_invisible(card.title).strip()
        description = strip_invisible(card.description).strip()
        if not title:
            raise InvalidArgumentError("The link card needs a title.")
        if graphemes(title) > LINK_TITLE_MAX:
            raise InvalidArgumentError(f"The link card title is over {LINK_TITLE_MAX} characters.")
        if graphemes(description) > LINK_DESCRIPTION_MAX:
            raise InvalidArgumentError(
                f"The link card description is over {LINK_DESCRIPTION_MAX} characters."
            )
        if strip_invisible(card.url) != card.url:
            raise InvalidArgumentError("The link card URL has invisible or control characters.")
        thumb = await draft_image(card.thumb, None) if card.thumb else None
        return DraftLinkCard(url=card.url, title=title, description=description, thumb=thumb)

    async def attach(
        drafts: list[DraftPost], files: list[MediaArg], link_card: LinkCardArg | None
    ) -> list[DraftPost]:
        n = len(drafts)

        def index(post: int, what: str) -> int:
            if post > n:
                raise InvalidArgumentError(
                    f"{what} is attached to post {post}, but the draft has {n} post(s)."
                )
            return post - 1

        per_post: dict[int, list[DraftImage]] = {}
        videos: dict[int, list[DraftVideo]] = {}
        for arg in files:
            i = index(arg.post, repr(arg.path))
            source, loaded = await asyncio.to_thread(load_media, media, arg.path)
            alt = clean_alt(arg.alt, repr(source.path))
            if isinstance(loaded, str):
                videos.setdefault(i, []).append(
                    DraftVideo(
                        path=source.path,
                        sha256=source.sha256,
                        alt=alt,
                        mime=loaded,
                        size=len(source.data),
                    )
                )
            else:
                per_post.setdefault(i, []).append(_draft_image(source, loaded, alt))
        cards: dict[int, DraftLinkCard] = {}
        if link_card is not None:
            cards[index(link_card.post, "The link card")] = await draft_card(link_card)

        attached: list[DraftPost] = []
        for i, draft in enumerate(drafts):
            post_images = per_post.get(i, [])
            if len(post_images) > MAX_IMAGES_PER_POST:
                raise InvalidArgumentError(
                    f"Post {i + 1} has {len(post_images)} images; the limit is "
                    f"{MAX_IMAGES_PER_POST} per post."
                )
            if len(videos.get(i, [])) > 1:
                raise InvalidArgumentError(f"Post {i + 1} has more than one video; the limit is 1.")
            if sum((bool(post_images), i in videos, i in cards)) > 1:
                raise InvalidArgumentError(
                    f"Post {i + 1} has more than one kind of attachment; a post can carry "
                    "images, a video or a link card, not several."
                )
            attached.append(
                draft.model_copy(
                    update={
                        "images": post_images,
                        "video": videos[i][0] if i in videos else None,
                        "link_card": cards.get(i),
                    }
                )
            )
        return attached

    async def verify_media(draft: Draft) -> dict[str, bytes]:
        """Re-read every attached file, check it is what the preview showed, and
        return the bytes to upload, keyed by ``sha256``."""
        files: dict[str, bytes] = {}

        def changed(path: str) -> PreviewError:
            return PreviewError(
                f"{path!r} changed after the preview, so nothing was published. Call "
                "prepare_post again and show the user the new preview."
            )

        async def image(expected: DraftImage) -> None:
            try:
                source, processed = await asyncio.to_thread(load_image, media, expected.path)
            except MediaError as exc:
                raise PreviewError(f"{exc} Nothing was published.") from None
            if (source.sha256, processed.sha256) != (expected.source_sha256, expected.sha256):
                raise changed(expected.path)
            files[expected.sha256] = processed.data

        for part in draft.parts:
            for img in part.images:
                await image(img)
            if part.link_card is not None and part.link_card.thumb is not None:
                await image(part.link_card.thumb)
            if part.video is not None:
                try:
                    source, _ = await asyncio.to_thread(load_video, media, part.video.path)
                except MediaError as exc:
                    raise PreviewError(f"{exc} Nothing was published.") from None
                if source.sha256 != part.video.sha256:
                    raise changed(part.video.path)
                files[part.video.sha256] = source.data
        return files

    @server.tool(title="Prepare post", annotations=PREPARE)
    async def prepare_post(
        text: Annotated[
            str | None,
            Field(
                max_length=20_000,
                description="Post text; longer than 300 characters is split into a thread.",
            ),
        ] = None,
        parts: Annotated[
            list[Annotated[str, Field(max_length=20_000)]] | None,
            Field(
                max_length=MAX_PARTS,
                description="Thread posts in order, instead of text, to control the split.",
            ),
        ] = None,
        reply_to: Annotated[
            str | None,
            Field(max_length=2048, description="Post to reply to: bsky.app URL or AT-URI."),
        ] = None,
        quote: Annotated[
            str | None,
            Field(max_length=2048, description="Post to quote: bsky.app URL or AT-URI."),
        ] = None,
        langs: Annotated[
            list[LangCode] | None,
            Field(max_length=3, description='Post languages, e.g. ["en"].'),
        ] = None,
        media: Annotated[
            list[MediaArg] | None,
            Field(
                max_length=20,
                description="Image or video files with alt text: up to 4 images or 1 video a post.",
            ),
        ] = None,
        link_card: Annotated[
            LinkCardArg | None, Field(description="Link preview card, shown as given.")
        ] = None,
        who_can_reply: Annotated[
            list[ReplyRule] | None,
            Field(max_length=3, description="New threads only; omit to let everyone reply."),
        ] = None,
        allow_quotes: Annotated[
            bool, Field(description="False stops others from quoting these posts.")
        ] = True,
        content_labels: Annotated[
            list[ContentLabel] | None,
            Field(max_length=4, description="Warnings for adult or graphic content."),
        ] = None,
    ) -> Annotated[CallToolResult, PostPreview]:
        """Prepare a post, thread, reply or quote and return a preview to show the user; publishes nothing."""  # noqa: E501
        with translate_errors():
            if (text is None) == (parts is None):
                raise InvalidArgumentError("Pass either text or parts, not both and not neither.")
            raw = [text] if text is not None else list(parts or [])
            warnings: list[str] = []

            cleaned = [strip_invisible(r) for r in raw]
            if cleaned != raw:
                warnings.append("Invisible or control characters were removed from the text.")
            empty = sum(1 for chunk in cleaned if not chunk.strip())
            if parts is not None and 0 < empty < len(cleaned):
                warnings.append(f"{empty} empty part(s) were dropped from the thread.")
            texts: list[str] = []
            for chunk in cleaned:
                pieces = split_text(chunk)
                if len(pieces) > 1:
                    warnings.append(
                        f"Text over 300 characters was split into {len(pieces)} posts "
                        "at paragraph, sentence or word boundaries."
                    )
                texts.extend(pieces)
            if not texts:
                raise InvalidArgumentError("The post text is empty.")
            if len(texts) > MAX_PARTS:
                raise InvalidArgumentError(
                    f"That makes {len(texts)} posts; a thread can have at most {MAX_PARTS}."
                )

            rules: list[ReplyRule] | None = None
            if who_can_reply is not None:
                rules = list(dict.fromkeys(who_can_reply))
                if not rules or ("nobody" in rules and len(rules) > 1):
                    raise InvalidArgumentError(
                        'who_can_reply is ["nobody"], or any of "mentioned", "following", '
                        '"followers"; omit it to let everyone reply.'
                    )
                if reply_to is not None:
                    raise InvalidArgumentError(
                        "who_can_reply works only for new threads, not for a reply in "
                        "someone else's thread."
                    )

            handles: dict[str, str | None] = {}
            drafts = [
                DraftPost(text=t, facets=await build_facets(t, handles, warnings)) for t in texts
            ]
            drafts = await attach(drafts, media or [], link_card)

            reply_info = quote_info = None
            parent = root = quoted = None
            if reply_to is not None:
                reply_info = await client.get_post_info(await resolve_post_uri(client, reply_to))
                parent = StrongRef(uri=reply_info.uri, cid=reply_info.cid)
                root = reply_info.root or parent
            if quote is not None:
                quote_info = await client.get_post_info(await resolve_post_uri(client, quote))
                quoted = StrongRef(uri=quote_info.uri, cid=quote_info.cid)

            unique_langs = list(dict.fromkeys(lang.lower() for lang in langs)) if langs else None
            labels = sorted(set(content_labels)) if content_labels else None
            draft = Draft(
                parts=drafts,
                reply_root=root,
                reply_parent=parent,
                quote=quoted,
                langs=unique_langs,
                labels=labels,
                reply_rules=rules,
                allow_quotes=allow_quotes,
            )
            preview = PostPreview(
                preview_id=preview_id_of(draft),
                expires_at=safety.previews.expiry(),
                parts=[
                    PreviewPart(
                        text=d.text,
                        graphemes=graphemes(d.text),
                        bytes=utf8_len(d.text),
                        facets=d.facets,
                        images=d.images,
                        video=d.video,
                        link_card=d.link_card,
                    )
                    for d in drafts
                ],
                reply_to=reply_info.url if reply_info else None,
                quote=quote_info.url if quote_info else None,
                langs=unique_langs,
                labels=labels,
                reply_rules=rules,
                allow_quotes=allow_quotes,
                records=draft.records(),
                warnings=list(dict.fromkeys(warnings)),
            )
            safety.previews.put(draft, preview)
            return tool_result(preview, render.preview(preview))

    async def confirm_publish(ctx: Context, preview_id: str) -> Ask:
        try:
            stored = safety.previews.peek(preview_id)
        except PreviewError:
            # publish_post checks the preview again, refuses and audits the refusal.
            return NotAsked(reason="not_needed")
        me = await lookup(client.me)
        if me is None:
            return NotAsked(reason="not_needed")
        p = stored.preview
        count = "1 post" if len(p.parts) == 1 else f"a thread of {len(p.parts)} posts"
        lines = [f"Publish {count} to Bluesky as @{me.handle}?"]
        if p.reply_to:
            lines.append(f"Reply to: {p.reply_to}")
        if p.quote:
            lines.append(f"Quoting: {p.quote}")
        if p.langs:
            lines.append(f"Languages: {', '.join(p.langs)}")
        lines.extend(render.post_settings(p))
        lines.append("")
        lines.append(render.draft_parts(p.parts))
        return ask(ctx, "\n".join(lines), dangerous=True)

    @server.tool(
        title="Publish post",
        annotations=_annotations(destructive=False, idempotent=False),
        meta=REQUIRES_USER,
    )
    async def publish_post(
        preview_id: Annotated[
            str,
            Field(
                pattern=r"^[0-9a-f]{64}$",
                description="preview_id returned by prepare_post, after the user approved it.",
            ),
        ],
        answer: Annotated[Answer, Resolve(confirm_publish)],
    ) -> Annotated[CallToolResult, PublishResult]:
        """Publish exactly what prepare_post previewed, by its preview_id; asks the user to confirm where supported."""  # noqa: E501
        tool = "publish_post"
        with translate_errors():
            with audited(tool, target="(preview)", preview_id=preview_id):
                stored = safety.previews.peek(preview_id)
                check(answer, dangerous=True)
                draft = stored.draft
                files = await verify_media(draft)
                safety.budget.reserve(draft.records())
                safety.previews.take(preview_id)
            per_post = _records_per_post(draft)

            published: list[StrongRef] = []
            for i, part in enumerate(draft.parts):
                first = i == 0
                target = draft.reply_parent.uri if first and draft.reply_parent else "(new post)"
                try:
                    with audited(tool, target=target, preview_id=preview_id):
                        ref = await client.create_post(
                            part,
                            reply_root=draft.reply_root
                            if first
                            else draft.reply_root or published[0],
                            reply_parent=draft.reply_parent if first else published[-1],
                            quote=draft.quote if first else None,
                            langs=draft.langs,
                            labels=draft.labels,
                            reply_rules=draft.reply_rules if first else None,
                            allow_quotes=draft.allow_quotes,
                            media=files,
                        )
                except BaseException as exc:
                    safety.budget.refund(sum(per_post[i + 1 :]))
                    if not published or not isinstance(exc, Exception):
                        raise  # nothing to report yet, or cancelled: nobody is listening
                    reason = str(exc) if isinstance(exc, BlueskyError) else "unexpected error."
                    urls = ", ".join(_post_url(r.uri) for r in published)
                    raise ToolError(
                        f"Published {len(published)} of {len(draft.parts)} posts, then failed: "
                        f"{reason} Already published: {urls}. The preview is used up; ask the "
                        "user whether to delete these posts or to prepare the rest as replies."
                    ) from None
                safety.audit.record(
                    tool=tool, target=target, result="ok", preview_id=preview_id, record_uri=ref.uri
                )
                published.append(ref)

            result = PublishResult(
                posts=[PublishedPost(uri=r.uri, url=_post_url(r.uri)) for r in published],
                budget_left=safety.budget.remaining(),
            )
            return tool_result(result, render.published(result))

    # -- like / follow --

    async def confirm_like(ctx: Context, post: str) -> Ask:
        if not safety.require_confirmation:
            return NotAsked(reason="not_needed")  # skip the lookup: nothing to ask
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or info.my_like_uri:
            return NotAsked(reason="not_needed")
        message = f"Like this post by @{info.author_handle}?\n{info.url}"
        return ask(ctx, f"{message}\n\n{_excerpt(info)}", dangerous=False)

    @server.tool(
        title="Like post",
        annotations=_annotations(destructive=False, idempotent=True),
        meta=REQUIRES_USER,
    )
    async def like_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_like)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Like a post; does nothing if you already liked it."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            if info.my_like_uri:
                return write_result(
                    "liked", uri, info.url, changed=False, record_uri=info.my_like_uri
                )
            with audited("like_post", uri):
                check(answer, dangerous=False)
                ref = StrongRef(uri=info.uri, cid=info.cid)
                like_uri = await write_one("like_post", uri, lambda: client.like(ref))
            return write_result("liked", uri, info.url, changed=True, record_uri=like_uri)

    async def actor_info_or_none(actor: str) -> ActorInfo | None:
        did = await lookup(lambda: resolve_actor_did(client, actor))
        return await lookup(lambda: client.get_actor_info(did)) if did else None

    async def confirm_follow(ctx: Context, actor: str) -> Ask:
        if not safety.require_confirmation:
            return NotAsked(reason="not_needed")  # skip the lookup: nothing to ask
        info = await actor_info_or_none(actor)
        if info is None or info.my_follow_uri:
            return NotAsked(reason="not_needed")
        message = f"Follow @{info.handle}?\n{profile_web_url(info.handle)}"
        return ask(ctx, message, dangerous=False)

    @server.tool(
        title="Follow user",
        annotations=_annotations(destructive=False, idempotent=True),
        meta=REQUIRES_USER,
    )
    async def follow_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_follow)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Follow an account; does nothing if you already follow it."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            with audited("follow_user", did):
                if did == (await client.me()).did:
                    raise NotAllowedError("You cannot follow yourself.")
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            if info.my_follow_uri:
                return write_result(
                    "followed", did, url, changed=False, record_uri=info.my_follow_uri
                )
            with audited("follow_user", did):
                check(answer, dangerous=False)
                follow_uri = await write_one("follow_user", did, lambda: client.follow(did))
            return write_result("followed", did, url, changed=True, record_uri=follow_uri)

    if not full:
        return

    # -- destructive (full mode only) --

    async def confirm_unlike(ctx: Context, post: str) -> Ask:
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_post_info(uri)) if uri else None
        if info is None or not info.my_like_uri:
            return NotAsked(reason="not_needed")
        message = f"Remove your like from this post by @{info.author_handle}?\n{info.url}"
        return ask(ctx, f"{message}\n\n{_excerpt(info)}", dangerous=True)

    @server.tool(
        title="Unlike post",
        annotations=_annotations(destructive=True, idempotent=True),
        meta=REQUIRES_USER,
    )
    async def unlike_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_unlike)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Remove your like from a post; does nothing if you have not liked it."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            info = await client.get_post_info(uri)
            like_uri = info.my_like_uri
            if not like_uri:
                return write_result("unliked", uri, info.url, changed=False)
            with audited("unlike_post", uri):
                check(answer, dangerous=True)
                await write_one("unlike_post", uri, lambda: client.unlike(like_uri))
            return write_result("unliked", uri, info.url, changed=True)

    async def confirm_unfollow(ctx: Context, actor: str) -> Ask:
        info = await actor_info_or_none(actor)
        if info is None or not info.my_follow_uri:
            return NotAsked(reason="not_needed")
        return ask(ctx, f"Unfollow @{info.handle}?", dangerous=True)

    @server.tool(
        title="Unfollow user",
        annotations=_annotations(destructive=True, idempotent=True),
        meta=REQUIRES_USER,
    )
    async def unfollow_user(
        actor: ActorArg, answer: Annotated[Answer, Resolve(confirm_unfollow)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Unfollow an account; does nothing if you do not follow it."""
        with translate_errors():
            did = await resolve_actor_did(client, actor)
            info = await client.get_actor_info(did)
            url = profile_web_url(info.handle)
            follow_uri = info.my_follow_uri
            if not follow_uri:
                return write_result("unfollowed", did, url, changed=False)
            with audited("unfollow_user", did):
                check(answer, dangerous=True)
                await write_one("unfollow_user", did, lambda: client.unfollow(follow_uri))
            return write_result("unfollowed", did, url, changed=True)

    async def confirm_delete(ctx: Context, post: str) -> Ask:
        # get_own_post refuses other accounts' posts; the tool body refuses and audits.
        uri = await lookup(lambda: resolve_post_uri(client, post))
        info = await lookup(lambda: client.get_own_post(uri)) if uri else None
        if info is None:
            return NotAsked(reason="not_needed")
        message = f"Delete your post permanently? This cannot be undone.\n{info.url}"
        return ask(ctx, f"{message}\n\n{_excerpt(info)}", dangerous=True)

    @server.tool(
        title="Delete post",
        annotations=_annotations(destructive=True, idempotent=True),
        meta=REQUIRES_USER,
    )
    async def delete_post(
        post: PostArg, answer: Annotated[Answer, Resolve(confirm_delete)]
    ) -> Annotated[CallToolResult, WriteResult]:
        """Delete one of your own posts permanently; does nothing if it is already gone."""
        with translate_errors():
            uri = await resolve_post_uri(client, post)
            with audited("delete_post", uri):
                await require_own(uri)
            info = await own_post_or_none(uri)
            if info is None:
                return write_result("deleted", uri, None, changed=False)
            with audited("delete_post", uri):
                check(answer, dangerous=True)
                await write_one("delete_post", uri, lambda: client.delete_post(uri))
            return write_result("deleted", uri, info.url, changed=True)


def _post_url(uri: str) -> str:
    return post_web_url(uri, parse_post(uri).repo)


def _records_per_post(draft: Draft) -> list[int]:
    """Budget each post of a draft uses: the post and the gates written with it."""
    counts: list[int] = []
    for i in range(len(draft.parts)):
        n = 1
        if i == 0 and draft.reply_rules is not None and draft.reply_parent is None:
            n += 1
        if not draft.allow_quotes:
            n += 1
        counts.append(n)
    return counts


def _draft_image(source: MediaFile, image: ProcessedImage, alt: str) -> DraftImage:
    return DraftImage(
        path=source.path,
        source_sha256=source.sha256,
        sha256=image.sha256,
        alt=alt,
        mime=image.mime,
        width=image.width,
        height=image.height,
        size=len(image.data),
        notes=image.notes,
    )
