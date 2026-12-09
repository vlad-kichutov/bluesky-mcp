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
    Facet,
    Notification,
    NotificationsResult,
    Post,
    PostPreview,
    PostsResult,
    Profile,
    ProfileResult,
    PublishResult,
    SearchResult,
    ThreadNode,
    ThreadResult,
    UnansweredMentionsResult,
    WriteResult,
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
        lines.append(f"link: {_u(embed.link.url) or '(unsafe URL omitted)'}{title}")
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


# --- writing --------------------------------------------------------------------------


def _facet(f: Facet) -> str:
    if f.type == "mention":
        return f"{f.text} ({f.value})"
    return f"#{f.value}" if f.type == "tag" else f.value


QUOTE_MARK = "\u2502 "  # "│ ": every quoted line starts with it, so text cannot pose as UI


def quoted(text: str) -> str:
    """Text inside a confirmation question, so it cannot pass for the question itself.

    Every line is prefixed with a bar, so the text cannot fake a separator or a
    header; runs of blank lines are collapsed, so padding cannot push the end of
    the text out of view.
    """
    lines: list[str] = []
    blank = 0
    for line in text.split("\n"):
        if line.strip():
            if blank > 1:
                lines.append(f"{QUOTE_MARK}[{blank} blank lines]")
            elif blank == 1:
                lines.append(QUOTE_MARK.rstrip())
            blank = 0
            lines.append(QUOTE_MARK + line)
        else:
            blank += 1
    return "\n".join(lines)


def draft_parts(texts: list[str]) -> str:
    """The exact text of each part, as shown to the user for confirmation."""
    if len(texts) == 1:
        return quoted(texts[0])
    return "\n\n".join(
        f"--- post {i}/{len(texts)} ---\n{quoted(t)}" for i, t in enumerate(texts, 1)
    )


def preview(p: PostPreview) -> str:
    kind = "thread of " + str(len(p.parts)) + " posts" if len(p.parts) > 1 else "post"
    lines = [f"Preview of a {kind}. Nothing is published yet."]
    if p.reply_to:
        lines.append(f"Reply to: {p.reply_to}")
    if p.quote:
        lines.append(f"Quotes: {p.quote}")
    if p.langs:
        lines.append(f"Languages: {', '.join(p.langs)}")
    for i, part in enumerate(p.parts, 1):
        lines.append("")
        lines.append(f"--- post {i}/{len(p.parts)} ({part.graphemes}/300 characters) ---")
        lines.append(part.text)
        if part.facets:
            lines.append(f"[clickable: {', '.join(_facet(f) for f in part.facets)}]")
    if p.warnings:
        lines.append("")
        lines.append("Warnings:")
        lines.extend(f"- {w}" for w in p.warnings)
    lines.append("")
    lines.append(
        f"preview_id: {p.preview_id} (valid until {_time(p.expires_at)}). Show this preview "
        "to the user and call publish_post with this preview_id only after they approve it."
    )
    return "\n".join(lines)


def published(r: PublishResult) -> str:
    urls = "\n".join(f"{i}. {p.url}" for i, p in enumerate(r.posts, 1))
    noun = "post" if len(r.posts) == 1 else f"{len(r.posts)} posts"
    return f"Published {noun}:\n{urls}\n\nWrites left this hour: {r.budget_left}"


_DONE = {
    "liked": ("Liked", "Already liked; nothing changed."),
    "unliked": ("Like removed", "Not liked; nothing changed."),
    "followed": ("Followed", "Already following; nothing changed."),
    "unfollowed": ("Unfollowed", "Not following; nothing changed."),
    "deleted": ("Deleted", "Already deleted; nothing changed."),
}


def write_result(r: WriteResult) -> str:
    done, unchanged = _DONE[r.action]
    head = f"{done}: {r.url or r.target}" if r.changed else unchanged
    return f"{head}\nWrites left this hour: {r.budget_left}"
