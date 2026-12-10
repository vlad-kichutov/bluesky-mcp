"""Output models: compact, typed views of Bluesky objects.

These are both what the client layer returns and what tools publish as
``structuredContent``. Every string written by a third party is an
``Untrusted`` value; identifiers (DIDs, handles, URIs) and numbers are not,
because their format is validated by Bluesky itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from bluesky_mcp.untrusted import Untrusted


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


# --- building blocks ------------------------------------------------------------


class Author(_Model):
    """An account, as shown next to a post or notification."""

    did: str
    handle: str
    display_name: Untrusted | None = None
    url: str = Field(description="bsky.app profile URL.")


class Link(_Model):
    """An external link card attached to a post."""

    url: Untrusted | None = Field(
        default=None,
        description="Plain http(s) URL chosen by the post author; omitted if it looked unsafe.",
    )
    title: Untrusted | None = None
    description: Untrusted | None = None


class QuotedPost(_Model):
    """A post quoted by another post (one level deep)."""

    uri: str
    url: str | None = None
    author: Author | None = None
    text: Untrusted | None = None
    created_at: datetime | None = None
    unavailable: Literal["not_found", "blocked", "detached"] | None = Field(
        default=None, description="Set when the quoted post cannot be shown."
    )


EmbedKind = Literal["images", "video", "link", "quote", "quote_with_media"]


class Embed(_Model):
    """Media and records attached to a post (only with verbosity=full)."""

    image_alts: list[Untrusted | None] = Field(
        default_factory=list[Untrusted | None], description="Alt text of each image."
    )
    video_alt: Untrusted | None = None
    has_video: bool = False
    link: Link | None = None
    quote: QuotedPost | None = None


class Post(_Model):
    """A post. ``text`` is untrusted third-party content."""

    uri: str = Field(description="AT-URI of the post.")
    url: str = Field(description="bsky.app URL of the post.")
    author: Author
    text: Untrusted | None = None
    created_at: datetime | None = Field(default=None, description="Time claimed by the author.")
    indexed_at: datetime | None = None
    reply_count: int = 0
    repost_count: int = 0
    like_count: int = 0
    quote_count: int = 0
    reply_parent_uri: str | None = Field(default=None, description="Set if this post is a reply.")
    reply_root_uri: str | None = None
    reposted_by: Author | None = Field(default=None, description="Set for reposts in a feed.")
    embed_kind: EmbedKind | None = None
    # verbosity=full only
    cid: str | None = None
    langs: list[str] | None = None
    embed: Embed | None = None

    def compact(self) -> Post:
        """Drop the fields that are only shown with verbosity=full."""
        return self.model_copy(update={"cid": None, "langs": None, "embed": None})


class Profile(_Model):
    """An account profile, with the relationship to the logged-in user."""

    did: str
    handle: str
    url: str
    display_name: Untrusted | None = None
    bio: Untrusted | None = None
    followers_count: int | None = None
    follows_count: int | None = None
    posts_count: int | None = None
    created_at: datetime | None = None
    you_follow: bool = Field(default=False, description="The logged-in user follows this account.")
    follows_you: bool = Field(default=False, description="This account follows the logged-in user.")
    you_block: bool = False
    blocks_you: bool = False
    muted: bool = False


class Account(_Model):
    """An account in a list (followers, likes, search), with its relationship to you."""

    did: str
    handle: str
    url: str
    display_name: Untrusted | None = None
    bio: Untrusted | None = None
    you_follow: bool = False
    follows_you: bool = False
    muted: bool = False
    you_block: bool = False


NotificationType = Literal["mention", "reply", "quote", "follow", "like", "repost"]


class Notification(_Model):
    """A notification. ``text`` is set for mentions, replies and quotes."""

    type: str = Field(description="mention, reply, quote, follow, like, repost or other.")
    author: Author
    at: datetime | None = Field(default=None, description="When it happened.")
    is_read: bool
    uri: str = Field(description="AT-URI of the record that caused it (post, like, follow).")
    url: str = Field(description="bsky.app URL to open: the post, or the profile for follows.")
    subject_uri: str | None = Field(
        default=None, description="Your post that was liked, reposted or quoted."
    )
    text: Untrusted | None = None


class PostReaction(_Model):
    """Likes and reposts one of your posts got in a period."""

    url: str
    likes: int = 0
    reposts: int = 0


class CatchUpResult(_Model):
    """What happened since a time, in one bounded summary."""

    since: datetime
    to_answer: list[Notification] = Field(
        description="Mentions, replies and quotes you have not replied to, newest first."
    )
    to_answer_total: int
    answered: int = Field(description="Mentions, replies and quotes you already replied to.")
    new_followers: list[Author]
    new_followers_total: int
    likes: int
    reposts: int
    top_reacted: list[PostReaction] = Field(description="Your posts with the most reactions.")
    timeline_highlights: list[Post] = Field(
        description="Most engaged posts from accounts you follow."
    )
    timeline_scanned: int
    truncated: bool = Field(description="True if the period had more than was read.")


class ThreadNode(_Model):
    """A post in a thread with its replies (depth-limited)."""

    post: Post
    replies: list[ThreadNode] = Field(default_factory=list["ThreadNode"])
    hidden_replies: int = Field(
        default=0, description="Replies not shown: beyond depth, blocked or deleted."
    )


class Me(_Model):
    """The logged-in account."""

    did: str
    handle: str


# --- tool results -----------------------------------------------------------------


class NotificationsResult(_Model):
    items: list[Notification]
    next_cursor: str | None = None


class UnansweredMentionsResult(_Model):
    items: list[Notification] = Field(
        description="Mentions, replies and quotes without your reply."
    )
    checked: int = Field(description="How many candidate notifications were checked.")
    truncated: bool = Field(
        description="True if older notifications in the period were not checked."
    )


FollowListKind = Literal["followers", "following", "known_followers"]


class AccountsResult(_Model):
    items: list[Account]
    next_cursor: str | None = None


EngagementKind = Literal["likes", "reposts", "quotes"]


class EngagementResult(_Model):
    """Who engaged with a post: accounts for likes and reposts, posts for quotes."""

    kind: EngagementKind
    post_url: str
    accounts: list[Account] = Field(default_factory=list[Account])
    posts: list[Post] = Field(default_factory=list["Post"])
    next_cursor: str | None = None


class FeedInfo(_Model):
    """A custom feed (feed generator)."""

    uri: str = Field(description="AT-URI; pass it, or url, to get_feed.")
    url: str
    name: Untrusted | None = None
    description: Untrusted | None = None
    creator: Author
    like_count: int | None = None


class FeedsResult(_Model):
    items: list[FeedInfo]
    next_cursor: str | None = None


ListPurpose = Literal["curate", "mod", "reference", "other"]


class ListInfo(_Model):
    """A list of accounts: a curated list, or a moderation list to mute or block."""

    uri: str = Field(description="AT-URI; pass it, or url, to get_list and the list writes.")
    url: str
    name: Untrusted
    description: Untrusted | None = None
    purpose: ListPurpose
    creator: Author
    member_count: int | None = None


class ListsResult(_Model):
    items: list[ListInfo]
    next_cursor: str | None = None


class ListResult(_Model):
    """A list with a page of its members."""

    list: ListInfo
    members: list[Account]
    next_cursor: str | None = None


class StarterPackInfo(_Model):
    """A starter pack: accounts and feeds someone recommends to new users."""

    uri: str
    url: str
    name: Untrusted
    description: Untrusted | None = None
    creator: Author
    list_uri: str | None = Field(
        default=None, description="Its list of accounts; get_list shows every member."
    )
    members_sample: list[Account] = Field(default_factory=list[Account])
    feeds: list[FeedInfo] = Field(default_factory=list[FeedInfo])
    joined_this_week: int | None = None
    joined_all_time: int | None = None


class Trend(_Model):
    """A topic trending on Bluesky. Topics come from what people post."""

    topic: Untrusted
    url: str | None = Field(default=None, description="bsky.app page for the topic.")
    post_count: int | None = None
    status: str | None = Field(default=None, description='"hot" when it is surging.')
    category: str | None = None


class TrendsResult(_Model):
    items: list[Trend]


class PostsResult(_Model):
    items: list[Post]
    next_cursor: str | None = None


class SearchResult(_Model):
    items: list[Post]
    next_cursor: str | None = None
    hits_total: int | None = Field(default=None, description="Approximate total matches.")


class ThreadResult(_Model):
    parents: list[Post] = Field(description="Ancestors of the requested post, root first.")
    thread: ThreadNode = Field(description="The requested post and its replies.")


class ProfileResult(_Model):
    profile: Profile
    recent_posts: list[Post] = Field(default_factory=list[Post])


# --- direct messages --------------------------------------------------------------


class Message(_Model):
    """A direct message. ``text`` is untrusted, even in your own conversations."""

    id: str
    sender: str = Field(description="Handle of the sender, or DID if unknown.")
    from_me: bool
    sent_at: datetime | None = None
    text: Untrusted | None = None
    deleted: bool = False


class Conversation(_Model):
    id: str
    with_accounts: list[Author] = Field(description="The other members.")
    unread: int = 0
    muted: bool = False
    is_request: bool = Field(
        default=False, description="True for a message request you have not accepted."
    )
    last_message: Message | None = None


class ConversationsResult(_Model):
    items: list[Conversation]
    next_cursor: str | None = None


class MessagesResult(_Model):
    conversation: Conversation
    items: list[Message] = Field(description="Newest first.")
    next_cursor: str | None = None


# --- analytics --------------------------------------------------------------------


class Engagement(_Model):
    likes: int = 0
    reposts: int = 0
    replies: int = 0
    quotes: int = 0

    @property
    def total(self) -> int:
        return self.likes + self.reposts + self.replies + self.quotes


class PostStats(_Model):
    """Engagement of one post, and how it compares with your recent posts."""

    post: Post
    engagement: Engagement
    age_hours: float | None = Field(default=None, description="Hours since it was posted.")
    per_hour: float | None = Field(default=None, description="Engagement per hour of age.")
    your_median: float | None = Field(
        default=None,
        description="Median engagement of your recent posts; set for your own posts only.",
    )
    vs_your_median: float | None = Field(
        default=None, description="This post's engagement divided by your median."
    )


class TopPost(_Model):
    url: str
    text: Untrusted | None = None
    created_at: datetime | None = None
    engagement: Engagement


class MyStats(_Model):
    """Your activity and the engagement it got over a period. Times are in UTC."""

    days: int
    since: datetime
    posts: int = Field(description="Your own posts, not counting replies.")
    replies: int
    reposts: int = Field(description="Posts by others that you reposted.")
    received: Engagement = Field(description="Engagement on your posts and replies.")
    average_per_post: float
    followers: int | None = None
    following: int | None = None
    top_posts: list[TopPost] = Field(description="Most engaged posts and replies, best first.")
    posts_by_weekday: dict[str, int] = Field(description="Posts and replies per weekday (UTC).")
    posts_by_hour: dict[int, int] = Field(description="Posts and replies per hour of day (UTC).")
    best_hours: list[int] = Field(
        description="Hours (UTC) whose posts got the most engagement on average."
    )
    scanned: int = Field(description="Items of your feed read.")
    complete: bool = Field(description="False if the period had more posts than were read.")


# --- writing ----------------------------------------------------------------------

FacetType = Literal["link", "mention", "tag"]


class Facet(_Model):
    """A rich-text feature in a post: a clickable link, mention or hashtag."""

    type: FacetType
    byte_start: int = Field(ge=0, description="UTF-8 byte offset where the feature starts.")
    byte_end: int = Field(ge=0, description="UTF-8 byte offset where the feature ends.")
    text: str = Field(description="The text the feature covers, e.g. @alice.bsky.social.")
    value: str = Field(description="Link URL, mentioned account DID, or tag without '#'.")


class StrongRef(_Model):
    """A pointer to one exact version of a record."""

    uri: str
    cid: str


ReplyRule = Literal["nobody", "mentioned", "following", "followers"]
"""Who may reply to a new thread; ``nobody`` excludes the others."""
ContentLabel = Literal["sexual", "nudity", "porn", "graphic-media"]
"""Self-labels for adult or graphic content."""


class DraftImage(_Model):
    """An image as it will be uploaded: the processed file, not the original."""

    path: str = Field(description="File path relative to the media folder.")
    source_sha256: str = Field(description="SHA-256 of the file on disk when previewed.")
    sha256: str = Field(description="SHA-256 of the processed image that will be uploaded.")
    alt: str = Field(description="Alt text, exactly as it will be published.")
    mime: str
    width: int
    height: int
    size: int = Field(description="Bytes of the processed image.")
    notes: list[str] = Field(default_factory=list[str], description="What processing changed.")


class DraftVideo(_Model):
    path: str = Field(description="File path relative to the media folder.")
    sha256: str = Field(description="SHA-256 of the file; it is uploaded unchanged.")
    alt: str
    mime: str
    size: int


class DraftLinkCard(_Model):
    """A link preview card (external embed)."""

    url: str
    title: str
    description: str = ""
    thumb: DraftImage | None = None


class DraftPost(_Model):
    """One post ready to be written: final text, facets and attachments."""

    text: str
    facets: list[Facet] = Field(default_factory=list[Facet])
    images: list[DraftImage] = Field(default_factory=list[DraftImage])
    video: DraftVideo | None = None
    link_card: DraftLinkCard | None = None


class Draft(_Model):
    """Everything ``publish_post`` will write. Its hash is the ``preview_id``."""

    parts: list[DraftPost]
    reply_root: StrongRef | None = None
    reply_parent: StrongRef | None = None
    quote: StrongRef | None = None
    langs: list[str] | None = None
    labels: list[ContentLabel] | None = None
    reply_rules: list[ReplyRule] | None = None
    allow_quotes: bool = True

    def records(self) -> int:
        """Records written on publish: posts, a thread gate and post gates."""
        gates = 0
        if self.reply_rules is not None and self.reply_parent is None:
            gates += 1  # one thread gate, on the first post
        if not self.allow_quotes:
            gates += len(self.parts)  # one post gate per post
        return len(self.parts) + gates


class PostInfo(_Model):
    """What write tools need to know about an existing post."""

    uri: str
    cid: str
    url: str
    author_did: str
    author_handle: str
    text: Untrusted | None = None
    root: StrongRef | None = Field(default=None, description="Thread root if this is a reply.")
    my_like_uri: str | None = None
    my_repost_uri: str | None = None
    bookmarked: bool = False


class ActorInfo(_Model):
    """What write tools need to know about an account."""

    did: str
    handle: str
    my_follow_uri: str | None = None
    muted: bool = False
    my_block_uri: str | None = None


class PreviewPart(_Model):
    text: str = Field(description="Exact text that will be published.")
    graphemes: int = Field(description="Length in graphemes (Bluesky limit: 300).")
    bytes: int = Field(description="Length in UTF-8 bytes (Bluesky limit: 3000).")
    facets: list[Facet] = Field(default_factory=list[Facet])
    images: list[DraftImage] = Field(default_factory=list[DraftImage])
    video: DraftVideo | None = None
    link_card: DraftLinkCard | None = None


class PostPreview(_Model):
    preview_id: str = Field(description="Pass to publish_post to publish exactly this.")
    expires_at: datetime
    parts: list[PreviewPart] = Field(description="One entry per post; several make a thread.")
    reply_to: str | None = Field(default=None, description="bsky.app URL of the post replied to.")
    quote: str | None = Field(default=None, description="bsky.app URL of the quoted post.")
    langs: list[str] | None = None
    labels: list[ContentLabel] | None = None
    reply_rules: list[ReplyRule] | None = Field(
        default=None, description="Who may reply; null means everyone."
    )
    allow_quotes: bool = True
    records: int = Field(default=1, description="Writes this will use from the hourly budget.")
    warnings: list[str] = Field(default_factory=list[str])


class PublishedPost(_Model):
    uri: str
    url: str


class PublishResult(_Model):
    posts: list[PublishedPost] = Field(description="Published posts, in thread order.")
    budget_left: int = Field(description="Writes left in the current hour.")


WriteAction = Literal[
    "liked",
    "unliked",
    "followed",
    "unfollowed",
    "deleted",
    "reposted",
    "unreposted",
    "muted",
    "unmuted",
    "blocked",
    "unblocked",
    "marked_read",
    "bookmarked",
    "unbookmarked",
    "list_created",
    "list_deleted",
    "added_to_list",
    "removed_from_list",
    "message_sent",
]


class WriteResult(_Model):
    action: WriteAction
    target: str = Field(description="AT-URI of the post or list, or DID of the account.")
    url: str | None = Field(default=None, description="bsky.app URL of the target.")
    changed: bool = Field(description="False if it was already in this state; nothing written.")
    record_uri: str | None = Field(
        default=None, description="AT-URI of the new record (like, follow, list...)."
    )
    budget_left: int = Field(description="Writes left in the current hour.")
