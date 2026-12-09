"""An in-memory ``BlueskyClient`` and builders for our models, for tool tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from bluesky_mcp.bluesky import NotFoundError
from bluesky_mcp.models import (
    Author,
    Embed,
    Link,
    Me,
    Notification,
    NotificationsResult,
    Post,
    PostsResult,
    Profile,
    SearchResult,
    ThreadNode,
    ThreadResult,
)
from bluesky_mcp.untrusted import untrusted

NOW = datetime.now(UTC)
T = TypeVar("T")
ME = Me(did="did:plc:me", handle="me.bsky.social")


def author(name: str, display: str | None = None) -> Author:
    return Author(
        did=f"did:plc:{name}",
        handle=f"{name}.bsky.social",
        display_name=untrusted(display),
        url=f"https://bsky.app/profile/{name}.bsky.social",
    )


def post(
    rkey: str,
    by: str = "alice",
    text: str = "hello",
    *,
    age: timedelta = timedelta(hours=1),
    reply_to: str | None = None,
    reposted_by: Author | None = None,
) -> Post:
    uri = f"at://did:plc:{by}/app.bsky.feed.post/{rkey}"
    return Post(
        uri=uri,
        url=f"https://bsky.app/profile/{by}.bsky.social/post/{rkey}",
        author=author(by),
        text=untrusted(text),
        created_at=NOW - age,
        indexed_at=NOW - age,
        reply_count=1,
        like_count=2,
        reply_parent_uri=reply_to,
        reply_root_uri=reply_to,
        reposted_by=reposted_by,
        embed_kind="link",
        cid=f"cid-{rkey}",
        langs=["en"],
        embed=Embed(link=Link(url="https://example.com", title=untrusted("Example"))),
    )


def notification(
    rkey: str,
    type_: str = "mention",
    by: str = "bob",
    text: str | None = "hi @me",
    *,
    age: timedelta = timedelta(hours=1),
    is_read: bool = False,
) -> Notification:
    uri = f"at://did:plc:{by}/app.bsky.feed.post/{rkey}"
    return Notification(
        type=type_,
        author=author(by),
        at=NOW - age,
        is_read=is_read,
        uri=uri,
        url=f"https://bsky.app/profile/{by}.bsky.social/post/{rkey}",
        text=untrusted(text),
    )


def profile(name: str = "alice", **kwargs: Any) -> Profile:
    data: dict[str, Any] = {
        "did": f"did:plc:{name}",
        "handle": f"{name}.bsky.social",
        "url": f"https://bsky.app/profile/{name}.bsky.social",
        "display_name": untrusted(name.title()),
        "bio": untrusted("I write about AI"),
        "followers_count": 10,
        "follows_count": 5,
        "posts_count": 42,
        "created_at": NOW - timedelta(days=100),
    }
    data.update(kwargs)
    return Profile(**data)


def _paginate(items: list[T], limit: int, cursor: str | None) -> tuple[list[T], str | None]:
    start = int(cursor) if cursor else 0
    end = start + limit
    return items[start:end], (str(end) if end < len(items) else None)


@dataclass
class FakeBluesky:
    """In-memory implementation of the ``BlueskyClient`` protocol."""

    notifications: list[Notification] = field(default_factory=list[Notification])
    timeline: list[Post] = field(default_factory=list[Post])
    search_results: list[Post] = field(default_factory=list[Post])
    threads: dict[str, ThreadResult] = field(default_factory=dict[str, ThreadResult])
    profiles: dict[str, Profile] = field(default_factory=dict[str, Profile])
    author_feeds: dict[str, list[Post]] = field(default_factory=dict[str, list[Post]])
    handles: dict[str, str] = field(default_factory=dict[str, str])
    timeline_page_cap: int | None = None
    """Return at most this many timeline items per page, like a sparse AppView page."""
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]]
    )

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if self.error is not None:
            raise self.error

    def called(self, name: str) -> list[dict[str, Any]]:
        return [kwargs for call, kwargs in self.calls if call == name]

    async def me(self) -> Me:
        self._record("me")
        return ME

    async def resolve_handle(self, handle: str) -> str:
        self._record("resolve_handle", handle=handle)
        if handle not in self.handles:
            raise NotFoundError("Unable to resolve handle.")
        return self.handles[handle]

    async def list_notifications(
        self, *, reasons: list[str] | None, limit: int, cursor: str | None
    ) -> NotificationsResult:
        self._record("list_notifications", reasons=reasons, limit=limit, cursor=cursor)
        items = [n for n in self.notifications if reasons is None or n.type in reasons]
        page, next_cursor = _paginate(items, limit, cursor)
        return NotificationsResult(items=page, next_cursor=next_cursor)

    async def get_timeline(self, *, limit: int, cursor: str | None) -> PostsResult:
        self._record("get_timeline", limit=limit, cursor=cursor)
        size = min(limit, self.timeline_page_cap or limit)
        page, next_cursor = _paginate(self.timeline, size, cursor)
        return PostsResult(items=page, next_cursor=next_cursor)

    async def search_posts(self, **kwargs: Any) -> SearchResult:
        self._record("search_posts", **kwargs)
        page, next_cursor = _paginate(self.search_results, kwargs["limit"], kwargs["cursor"])
        return SearchResult(
            items=page, next_cursor=next_cursor, hits_total=len(self.search_results)
        )

    async def get_thread(self, uri: str, *, depth: int, parent_height: int) -> ThreadResult:
        self._record("get_thread", uri=uri, depth=depth, parent_height=parent_height)
        if uri in self.threads:
            return self.threads[uri]
        raise NotFoundError("Post not found.")

    async def get_profile(self, actor: str) -> Profile:
        self._record("get_profile", actor=actor)
        for p in self.profiles.values():
            if actor in (p.did, p.handle):
                return p
        raise NotFoundError("Profile not found.")

    async def get_author_feed(
        self, actor: str, *, include_replies: bool, limit: int, cursor: str | None
    ) -> PostsResult:
        self._record(
            "get_author_feed",
            actor=actor,
            include_replies=include_replies,
            limit=limit,
            cursor=cursor,
        )
        items = [
            p
            for p in self.author_feeds.get(actor, [])
            if include_replies or p.reply_parent_uri is None
        ]
        page, next_cursor = _paginate(items, limit, cursor)
        return PostsResult(items=page, next_cursor=next_cursor)


def thread_with_replies(
    root: Post, replies: list[Post], parents: list[Post] | None = None
) -> ThreadResult:
    return ThreadResult(
        parents=parents or [],
        thread=ThreadNode(post=root, replies=[ThreadNode(post=r) for r in replies]),
    )
