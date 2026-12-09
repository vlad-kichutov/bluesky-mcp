"""Compact text rendering of tool results.

Tools return both ``structuredContent`` (JSON with a schema) and this text.
The text is what most clients put in front of the model, so it is short and
every piece of third-party text is wrapped in ``<untrusted>`` delimiters.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from bluesky_mcp.models import (
    Author,
    Embed,
    Notification,
    NotificationsResult,
    Post,
    PostsResult,
    Profile,
    ProfileResult,
    SearchResult,
    ThreadNode,
    ThreadResult,
    UnansweredMentionsResult,
)
from bluesky_mcp.untrusted import Untrusted, wrap

INDENT = "  "


def _time(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%MZ") if value else "unknown time"


def _u(value: Untrusted | None) -> str:
    return wrap(value.untrusted) if value else ""


def author(a: Author) -> str:
    name = f" {_u(a.display_name)}" if a.display_name else ""
    return f"@{a.handle}{name}"


def _embed_lines(embed: Embed) -> list[str]:
    lines: list[str] = []
    for i, alt in enumerate(embed.image_alts, 1):
        lines.append(f"image {i} alt: {_u(alt) or '(none)'}")
    if embed.has_video:
        lines.append(f"video alt: {_u(embed.video_alt) or '(none)'}")
    if embed.link:
        title = f" {_u(embed.link.title)}" if embed.link.title else ""
        lines.append(f"link: {embed.link.url or '(unsafe URL omitted)'}{title}")
        if embed.link.description:
            lines.append(f"link description: {_u(embed.link.description)}")
    if embed.quote:
        q = embed.quote
        if q.unavailable:
            lines.append(f"quotes {q.uri} ({q.unavailable})")
        else:
            who = f"@{q.author.handle}" if q.author else q.uri
            lines.append(f"quotes {who}: {_u(q.text)} {q.url or q.uri}")
    return lines


def post(p: Post, *, indent: str = "") -> str:
    meta = [
        author(p.author),
        _time(p.created_at or p.indexed_at),
        f"replies {p.reply_count}, reposts {p.repost_count}, "
        f"likes {p.like_count}, quotes {p.quote_count}",
    ]
    lines = [" · ".join(meta)]
    if p.reposted_by:
        lines.append(f"reposted by {author(p.reposted_by)}")
    if p.reply_parent_uri:
        lines.append(f"reply to {p.reply_parent_uri}")
    if p.embed is not None:
        lines.extend(_embed_lines(p.embed))
    elif p.embed_kind:
        lines.append(f"attached: {p.embed_kind}")
    if p.langs:
        lines.append(f"langs: {', '.join(p.langs)}")
    lines.append(_u(p.text) or "(no text)")
    lines.append(f"{p.url}  {p.uri}")
    return "\n".join(indent + line for line in lines)


def _posts(items: Iterable[Post]) -> str:
    return "\n\n".join(f"[{i}] {post(p)}" for i, p in enumerate(items, 1))


def _footer(next_cursor: str | None) -> str:
    return f"\n\nnext_cursor: {next_cursor}" if next_cursor else ""


def notification(n: Notification) -> str:
    head = f"{n.type} from {author(n.author)} · {_time(n.at)}"
    if not n.is_read:
        head += " · unread"
    lines = [head]
    if n.text:
        lines.append(_u(n.text))
    if n.subject_uri:
        lines.append(f"on your post {n.subject_uri}")
    lines.append(n.url)
    return "\n".join(lines)


def notifications(result: NotificationsResult) -> str:
    if not result.items:
        return "No notifications." + _footer(result.next_cursor)
    body = "\n\n".join(f"[{i}] {notification(n)}" for i, n in enumerate(result.items, 1))
    return f"{len(result.items)} notifications:\n\n{body}{_footer(result.next_cursor)}"


def unanswered(result: UnansweredMentionsResult) -> str:
    note = " Older notifications were not checked." if result.truncated else ""
    if not result.items:
        return f"No unanswered mentions (checked {result.checked}).{note}"
    body = "\n\n".join(f"[{i}] {notification(n)}\n{n.uri}" for i, n in enumerate(result.items, 1))
    return f"{len(result.items)} unanswered (checked {result.checked}).{note}\n\n{body}"


def posts(result: PostsResult, *, empty: str = "No posts.") -> str:
    if not result.items:
        return empty + _footer(result.next_cursor)
    return f"{len(result.items)} posts:\n\n{_posts(result.items)}{_footer(result.next_cursor)}"


def search(result: SearchResult) -> str:
    total = f" of ~{result.hits_total}" if result.hits_total else ""
    if not result.items:
        return "No posts found." + _footer(result.next_cursor)
    head = f"{len(result.items)}{total} posts found:"
    return f"{head}\n\n{_posts(result.items)}{_footer(result.next_cursor)}"


def _thread_node(node: ThreadNode, depth: int) -> list[str]:
    indent = INDENT * depth
    lines = [post(node.post, indent=indent)]
    if node.hidden_replies:
        lines.append(f"{indent}({node.hidden_replies} more replies not shown)")
    for reply in node.replies:
        lines.append("")
        lines.extend(_thread_node(reply, depth + 1))
    return lines


def thread(result: ThreadResult) -> str:
    parts: list[str] = []
    if result.parents:
        parts.append("Parents (root first):\n\n" + _posts(result.parents))
        parts.append("Requested post and replies:")
    parts.append("\n".join(_thread_node(result.thread, 0)))
    return "\n\n".join(parts)


def profile(p: Profile) -> str:
    rel = [
        label
        for flag, label in (
            (p.you_follow, "you follow them"),
            (p.follows_you, "they follow you"),
            (p.you_block, "you block them"),
            (p.blocks_you, "they block you"),
            (p.muted, "muted"),
        )
        if flag
    ]
    lines = [
        author(Author(did=p.did, handle=p.handle, display_name=p.display_name, url=p.url)),
        f"did: {p.did}",
        f"followers {p.followers_count}, following {p.follows_count}, posts {p.posts_count}",
        f"joined: {_time(p.created_at)}",
        "relationship: " + (", ".join(rel) if rel else "none"),
    ]
    if p.bio:
        lines.append(f"bio: {_u(p.bio)}")
    lines.append(p.url)
    return "\n".join(lines)


def profile_result(result: ProfileResult) -> str:
    text = profile(result.profile)
    if result.recent_posts:
        text += "\n\nRecent posts:\n\n" + _posts(result.recent_posts)
    return text
