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

    url: str | None = Field(
        default=None, description="Plain http(s) URL; omitted if it looked unsafe."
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
