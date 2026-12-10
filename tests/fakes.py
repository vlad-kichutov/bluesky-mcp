"""An in-memory ``BlueskyClient`` and builders for our models, for tool tests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from bluesky_mcp.bluesky import (
    ACCOUNT_HINT,
    AccountRequiredError,
    InvalidRequestError,
    NotFoundError,
    UpstreamError,
)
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
    FeedInfo,
    FeedsResult,
    Link,
    ListInfo,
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
    ReplyRule,
    SearchResult,
    StarterPackInfo,
    StrongRef,
    ThreadNode,
    ThreadResult,
    Trend,
    TrendsResult,
)
from bluesky_mcp.untrusted import Untrusted, untrusted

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
        embed=Embed(link=Link(url=untrusted("https://example.com"), title=untrusted("Example"))),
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

    public: bool = False
    """Public mode: no account, so me() fails as the real client's does."""
    notifications: list[Notification] = field(default_factory=list[Notification])
    timeline: list[Post] = field(default_factory=list[Post])
    search_results: list[Post] = field(default_factory=list[Post])
    threads: dict[str, ThreadResult] = field(default_factory=dict[str, ThreadResult])
    profiles: dict[str, Profile] = field(default_factory=dict[str, Profile])
    author_feeds: dict[str, list[Post]] = field(default_factory=dict[str, list[Post]])
    handles: dict[str, str] = field(default_factory=dict[str, str])
    post_infos: dict[str, PostInfo] = field(default_factory=dict[str, PostInfo])
    actor_infos: dict[str, ActorInfo] = field(default_factory=dict[str, ActorInfo])
    created: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    """Posts written by create_post, with their reply and quote refs."""
    fail_create_at: int | None = None
    """Make the n-th create_post call (0-based) fail, to test partial threads."""
    write_error: Exception | None = None
    """Raised by every write method (not by reads)."""
    timeline_page_cap: int | None = None
    """Return at most this many timeline items per page, like a sparse AppView page."""
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]]
    )
    follow_lists: dict[str, list[Account]] = field(default_factory=dict[str, list[Account]])
    """Keyed by "which:actor", e.g. "followers:did:plc:bob"."""
    likes: dict[str, list[Account]] = field(default_factory=dict[str, list[Account]])
    reposts: dict[str, list[Account]] = field(default_factory=dict[str, list[Account]])
    quotes: dict[str, list[Post]] = field(default_factory=dict[str, list[Post]])
    users: list[Account] = field(default_factory=list[Account])
    """Search results and suggestions."""
    feeds: dict[str, list[Post]] = field(default_factory=dict[str, list[Post]])
    feed_infos: list[FeedInfo] = field(default_factory=list[FeedInfo])
    """Search results; the saved feeds are the ones with ``saved_feed_uris``."""
    saved_feed_uris: list[str] = field(default_factory=list[str])
    trends: list[Trend] = field(default_factory=list[Trend])
    bookmarks: list[Post] = field(default_factory=list[Post])
    lists: dict[str, ListResult] = field(default_factory=dict[str, ListResult])
    """By AT-URI, with all members."""
    list_items: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    """(list URI, member DID) -> AT-URI of the list item record."""
    starter_packs: dict[str, StarterPackInfo] = field(default_factory=dict[str, StarterPackInfo])
    conversations: list[Conversation] = field(default_factory=list[Conversation])
    messages: dict[str, list[Message]] = field(default_factory=dict[str, list[Message]])
    """By conversation id, newest first."""
    closed_dms: set[str] = field(default_factory=set[str])
    """DIDs that do not accept messages from you."""
    dm_error: Exception | None = None

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if self.error is not None:
            raise self.error

    def called(self, name: str) -> list[dict[str, Any]]:
        return [kwargs for call, kwargs in self.calls if call == name]

    async def me(self) -> Me:
        self._record("me")
        if self.public:
            raise AccountRequiredError(ACCOUNT_HINT)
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

    # -- writing --

    def _write(self, name: str, **kwargs: Any) -> None:
        self._record(name, **kwargs)
        if self.write_error is not None:
            raise self.write_error

    async def get_post_info(self, uri: str) -> PostInfo:
        self._record("get_post_info", uri=uri)
        if uri in self.post_infos:
            return self.post_infos[uri]
        raise NotFoundError("Post not found (it may have been deleted).")

    async def get_own_post(self, uri: str) -> PostInfo:
        self._record("get_own_post", uri=uri)
        if uri in self.post_infos and self.post_infos[uri].author_did == ME.did:
            return self.post_infos[uri]
        raise NotFoundError("Could not locate record.")

    async def get_actor_info(self, actor: str) -> ActorInfo:
        self._record("get_actor_info", actor=actor)
        for a in self.actor_infos.values():
            if actor in (a.did, a.handle):
                return a
        raise NotFoundError("Profile not found.")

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
        n = len(self.created)
        if self.fail_create_at == n:
            self._record("create_post", text=post.text)
            raise UpstreamError("Bluesky did not answer.")
        self._write("create_post", text=post.text)
        ref = StrongRef(uri=f"at://{ME.did}/app.bsky.feed.post/new{n}", cid=f"c{n}")
        self.created.append(
            {
                "ref": ref,
                "post": post,
                "reply_root": reply_root,
                "reply_parent": reply_parent,
                "quote": quote,
                "langs": langs,
                "labels": labels,
                "reply_rules": reply_rules,
                "allow_quotes": allow_quotes,
                # Only the files this post uses, as the real client uploads them.
                "uploads": {k: v for k, v in (media or {}).items() if k in _attachment_keys(post)},
            }
        )
        return ref

    async def like(self, post: StrongRef) -> str:
        self._write("like", uri=post.uri, cid=post.cid)
        return f"at://{ME.did}/app.bsky.feed.like/l1"

    async def unlike(self, like_uri: str) -> None:
        self._write("unlike", like_uri=like_uri)

    async def follow(self, did: str) -> str:
        self._write("follow", did=did)
        return f"at://{ME.did}/app.bsky.graph.follow/f1"

    async def unfollow(self, follow_uri: str) -> None:
        self._write("unfollow", follow_uri=follow_uri)

    async def delete_post(self, uri: str) -> None:
        self._write("delete_post", uri=uri)

    # -- social --

    async def get_follow_list(
        self, actor: str, *, which: str, limit: int, cursor: str | None
    ) -> AccountsResult:
        self._record("get_follow_list", actor=actor, which=which, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.follow_lists.get(f"{which}:{actor}", []), limit, cursor)
        return AccountsResult(items=page, next_cursor=next_cursor)

    async def get_likes(self, uri: str, *, limit: int, cursor: str | None) -> AccountsResult:
        self._record("get_likes", uri=uri, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.likes.get(uri, []), limit, cursor)
        return AccountsResult(items=page, next_cursor=next_cursor)

    async def get_reposted_by(self, uri: str, *, limit: int, cursor: str | None) -> AccountsResult:
        self._record("get_reposted_by", uri=uri, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.reposts.get(uri, []), limit, cursor)
        return AccountsResult(items=page, next_cursor=next_cursor)

    async def get_quotes(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult:
        self._record("get_quotes", uri=uri, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.quotes.get(uri, []), limit, cursor)
        return PostsResult(items=page, next_cursor=next_cursor)

    async def search_users(self, query: str, *, limit: int, cursor: str | None) -> AccountsResult:
        self._record("search_users", query=query, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.users, limit, cursor)
        return AccountsResult(items=page, next_cursor=next_cursor)

    async def get_suggested_users(self, actor: str | None, *, limit: int) -> AccountsResult:
        self._record("get_suggested_users", actor=actor, limit=limit)
        return AccountsResult(items=self.users[:limit])

    async def repost(self, post: StrongRef) -> str:
        self._write("repost", uri=post.uri, cid=post.cid)
        return f"at://{ME.did}/app.bsky.feed.repost/r1"

    async def unrepost(self, repost_uri: str) -> None:
        self._write("unrepost", repost_uri=repost_uri)

    async def mute(self, did: str) -> None:
        self._write("mute", did=did)

    async def unmute(self, did: str) -> None:
        self._write("unmute", did=did)

    async def block(self, did: str) -> str:
        self._write("block", did=did)
        return f"at://{ME.did}/app.bsky.graph.block/b1"

    async def unblock(self, block_uri: str) -> None:
        self._write("unblock", block_uri=block_uri)

    async def mark_notifications_read(self) -> None:
        self._write("mark_notifications_read")

    # -- feeds --

    async def get_feed(self, uri: str, *, limit: int, cursor: str | None) -> PostsResult:
        self._record("get_feed", uri=uri, limit=limit, cursor=cursor)
        if uri not in self.feeds:
            raise NotFoundError("Unknown feed.")
        page, next_cursor = _paginate(self.feeds[uri], limit, cursor)
        return PostsResult(items=page, next_cursor=next_cursor)

    async def search_feeds(
        self, query: str | None, *, limit: int, cursor: str | None
    ) -> FeedsResult:
        self._record("search_feeds", query=query, limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.feed_infos, limit, cursor)
        return FeedsResult(items=page, next_cursor=next_cursor)

    async def get_saved_feeds(self) -> FeedsResult:
        self._record("get_saved_feeds")
        return FeedsResult(items=[f for f in self.feed_infos if f.uri in self.saved_feed_uris])

    async def get_trends(self, *, limit: int) -> TrendsResult:
        self._record("get_trends", limit=limit)
        return TrendsResult(items=self.trends[:limit])

    async def get_bookmarks(self, *, limit: int, cursor: str | None) -> PostsResult:
        self._record("get_bookmarks", limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.bookmarks, limit, cursor)
        return PostsResult(items=page, next_cursor=next_cursor)

    async def bookmark(self, post: StrongRef) -> None:
        self._write("bookmark", uri=post.uri, cid=post.cid)

    async def unbookmark(self, uri: str) -> None:
        self._write("unbookmark", uri=uri)

    # -- lists --

    async def get_lists(self, actor: str, *, limit: int, cursor: str | None) -> ListsResult:
        self._record("get_lists", actor=actor, limit=limit, cursor=cursor)
        mine = [
            r.list
            for r in self.lists.values()
            if actor in (r.list.creator.did, r.list.creator.handle)
        ]
        page, next_cursor = _paginate(mine, limit, cursor)
        return ListsResult(items=page, next_cursor=next_cursor)

    async def get_list(self, uri: str, *, limit: int, cursor: str | None) -> ListResult:
        self._record("get_list", uri=uri, limit=limit, cursor=cursor)
        if uri not in self.lists:
            raise NotFoundError("List not found.")
        found = self.lists[uri]
        page, next_cursor = _paginate(found.members, limit, cursor)
        return ListResult(list=found.list, members=page, next_cursor=next_cursor)

    async def get_starter_pack(self, uri: str) -> StarterPackInfo:
        self._record("get_starter_pack", uri=uri)
        if uri not in self.starter_packs:
            raise NotFoundError("Starter pack not found.")
        return self.starter_packs[uri]

    async def find_list_item(self, list_uri: str, did: str) -> str | None:
        self._record("find_list_item", list_uri=list_uri, did=did)
        return self.list_items.get((list_uri, did))

    async def create_list(self, name: str, description: str | None, purpose: str) -> str:
        self._write("create_list", list_name=name, description=description, purpose=purpose)
        uri = f"at://{ME.did}/app.bsky.graph.list/new{len(self.lists)}"
        self.lists[uri] = ListResult(list=list_info(uri.rsplit("/", 1)[-1], "me", name), members=[])
        return uri

    async def add_to_list(self, list_uri: str, did: str) -> str:
        self._write("add_to_list", list_uri=list_uri, did=did)
        item = f"at://{ME.did}/app.bsky.graph.listitem/i{len(self.list_items)}"
        self.list_items[(list_uri, did)] = item
        return item

    async def remove_from_list(self, item_uri: str) -> None:
        self._write("remove_from_list", item_uri=item_uri)

    async def delete_list(self, uri: str) -> None:
        self._write("delete_list", uri=uri)

    # -- direct messages --

    def _dm(self, name: str, **kwargs: Any) -> None:
        self._record(name, **kwargs)
        if self.dm_error is not None:
            raise self.dm_error

    async def list_conversations(self, *, limit: int, cursor: str | None) -> ConversationsResult:
        self._dm("list_conversations", limit=limit, cursor=cursor)
        page, next_cursor = _paginate(self.conversations, limit, cursor)
        return ConversationsResult(items=page, next_cursor=next_cursor)

    async def get_messages(
        self, conversation_id: str, *, limit: int, cursor: str | None
    ) -> MessagesResult:
        self._dm("get_messages", conversation_id=conversation_id, limit=limit, cursor=cursor)
        found = [c for c in self.conversations if c.id == conversation_id]
        if not found:
            raise InvalidRequestError("Bluesky rejected the request: InvalidConvo")
        page, next_cursor = _paginate(self.messages.get(conversation_id, []), limit, cursor)
        return MessagesResult(conversation=found[0], items=page, next_cursor=next_cursor)

    async def conversation_with(self, did: str, *, open_new: bool) -> Conversation | None:
        self._dm("conversation_with", did=did, open_new=open_new)
        for c in self.conversations:
            if [a.did for a in c.with_accounts] == [did]:
                return c
        if not open_new:
            return None
        if did in self.closed_dms:
            raise InvalidRequestError("This account does not accept messages from you.")
        name = did.removeprefix("did:plc:")
        opened = Conversation(id=f"c-{name}", with_accounts=[author(name)])
        self.conversations.append(opened)
        return opened

    async def send_message(self, conversation_id: str, text: str) -> Message:
        self._write("send_message", conversation_id=conversation_id, text=text)
        sent = Message(
            id=f"m{len(self.calls)}",
            sender=ME.handle,
            from_me=True,
            sent_at=datetime.now(UTC),
            text=untrusted(text),
        )
        self.messages.setdefault(conversation_id, []).insert(0, sent)
        return sent


def thread_with_replies(
    root: Post, replies: list[Post], parents: list[Post] | None = None
) -> ThreadResult:
    return ThreadResult(
        parents=parents or [],
        thread=ThreadNode(post=root, replies=[ThreadNode(post=r) for r in replies]),
    )


def post_info(
    rkey: str,
    by: str = "bob",
    text: str = "a post",
    *,
    liked: bool = False,
    reposted: bool = False,
    bookmarked: bool = False,
    root: StrongRef | None = None,
) -> PostInfo:
    uri = f"at://did:plc:{by}/app.bsky.feed.post/{rkey}"
    return PostInfo(
        uri=uri,
        cid=f"cid-{rkey}",
        url=f"https://bsky.app/profile/{by}.bsky.social/post/{rkey}",
        author_did=f"did:plc:{by}",
        author_handle=f"{by}.bsky.social",
        text=untrusted(text),
        root=root,
        my_like_uri=f"at://{ME.did}/app.bsky.feed.like/old" if liked else None,
        my_repost_uri=f"at://{ME.did}/app.bsky.feed.repost/old" if reposted else None,
        bookmarked=bookmarked,
    )


def actor_info(
    name: str, *, following: bool = False, muted: bool = False, blocked: bool = False
) -> ActorInfo:
    return ActorInfo(
        did=f"did:plc:{name}",
        handle=f"{name}.bsky.social",
        my_follow_uri=f"at://{ME.did}/app.bsky.graph.follow/old" if following else None,
        muted=muted,
        my_block_uri=f"at://{ME.did}/app.bsky.graph.block/old" if blocked else None,
    )


def account(name: str, bio: str | None = "I post about MCP", **flags: bool) -> Account:
    return Account(
        did=f"did:plc:{name}",
        handle=f"{name}.bsky.social",
        url=f"https://bsky.app/profile/{name}.bsky.social",
        display_name=untrusted(name.title()),
        bio=untrusted(bio),
        **flags,
    )


def _attachment_keys(post: DraftPost) -> set[str]:
    keys = {i.sha256 for i in post.images}
    if post.video is not None:
        keys.add(post.video.sha256)
    if post.link_card is not None and post.link_card.thumb is not None:
        keys.add(post.link_card.thumb.sha256)
    return keys


def feed_info(rkey: str, by: str = "alice", name: str = "MCP news") -> FeedInfo:
    uri = f"at://did:plc:{by}/app.bsky.feed.generator/{rkey}"
    return FeedInfo(
        uri=uri,
        url=f"https://bsky.app/profile/{by}.bsky.social/feed/{rkey}",
        name=untrusted(name),
        description=untrusted("Posts about the Model Context Protocol"),
        creator=author(by),
        like_count=12,
    )


def list_info(rkey: str, by: str = "me", name: str = "MCP people", **kw: Any) -> ListInfo:
    return ListInfo(
        uri=f"at://did:plc:{by}/app.bsky.graph.list/{rkey}",
        url=f"https://bsky.app/profile/{by}.bsky.social/lists/{rkey}",
        name=untrusted(name) or Untrusted(untrusted=""),
        description=untrusted("People who build MCP servers"),
        purpose=kw.pop("purpose", "curate"),
        creator=author(by),
        member_count=kw.pop("member_count", 2),
    )
