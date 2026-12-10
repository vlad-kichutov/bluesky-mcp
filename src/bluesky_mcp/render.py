"""Compact text rendering of tool results.

Tools return both ``structuredContent`` (JSON with a schema) and this text.
The text is what most clients put in front of the model, so it is short and
every piece of third-party text is wrapped in ``<untrusted>`` delimiters.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from bluesky_mcp.media import human_size
from bluesky_mcp.models import (
    Account,
    AccountsResult,
    Author,
    CatchUpResult,
    Conversation,
    ConversationsResult,
    Embed,
    Engagement,
    EngagementResult,
    Facet,
    FeedsResult,
    ListInfo,
    ListResult,
    ListsResult,
    Message,
    MessagesResult,
    MyStats,
    Notification,
    NotificationsResult,
    Post,
    PostInfo,
    PostPreview,
    PostsResult,
    PostStats,
    PreviewPart,
    Profile,
    ProfileResult,
    PublishResult,
    SearchResult,
    StarterPackInfo,
    ThreadNode,
    ThreadResult,
    TrendsResult,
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


CATCH_UP_TEXT = 200
"""Characters of each post or mention shown by catch_up; the full text is a call away."""


def _short(value: Untrusted | None) -> str:
    if value is None:
        return ""
    text = " ".join(value.untrusted.split())
    if len(text) > CATCH_UP_TEXT:
        text = text[: CATCH_UP_TEXT - 1] + "\u2026"
    return wrap(text)


def catch_up(r: CatchUpResult) -> str:
    lines = [f"Since {r.since:%Y-%m-%d %H:%M} UTC:"]
    if r.to_answer_total:
        more = r.to_answer_total - len(r.to_answer)
        lines.append(f"\nTo answer ({r.to_answer_total}; {r.answered} already answered):")
        for i, n in enumerate(r.to_answer, 1):
            lines.append(f"[{i}] {n.type} from {author(n.author)} {_time(n.at)}: {_short(n.text)}")
            lines.append(f"    {n.url}")
        if more:
            lines.append(f"... and {more} more: find_unanswered_mentions lists them all.")
    else:
        lines.append(f"\nNothing to answer ({r.answered} already answered).")
    if r.new_followers_total:
        names = ", ".join(f"@{a.handle}" for a in r.new_followers)
        more = r.new_followers_total - len(r.new_followers)
        lines.append(
            f"\nNew followers ({r.new_followers_total}): {names}"
            + (f" and {more} more" if more else "")
        )
    lines.append(f"Likes: {r.likes}, reposts: {r.reposts}.")
    for p in r.top_reacted:
        lines.append(f"- {p.likes} likes, {p.reposts} reposts on {p.url}")
    if r.timeline_highlights:
        lines.append(
            f"\nFrom your timeline (top {len(r.timeline_highlights)} of {r.timeline_scanned}):"
        )
        for p in r.timeline_highlights:
            total = p.like_count + p.repost_count + p.reply_count + p.quote_count
            lines.append(f"- {author(p.author)} ({total} reactions): {_short(p.text)}")
            lines.append(f"  {p.url}")
    if r.truncated:
        lines.append("\nThe period had more activity than was read; narrow `since` for detail.")
    return "\n".join(lines)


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


QUOTE_MARK = "│ "  # "│ ": every quoted line starts with it, so text cannot pose as UI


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


_REPLY_RULES = {
    "mentioned": "people you mention",
    "following": "people you follow",
    "followers": "your followers",
}


def post_settings(p: PostPreview) -> list[str]:
    """Reply, quote and label settings of a draft, one line each."""
    lines: list[str] = []
    if p.reply_rules is not None:
        who = (
            "nobody"
            if p.reply_rules == ["nobody"]
            else ", ".join(_REPLY_RULES[r] for r in p.reply_rules if r != "nobody")
        )
        lines.append(f"Who can reply: {who}")
    if not p.allow_quotes:
        lines.append("Quoting: turned off")
    if p.labels:
        lines.append(f"Content warnings: {', '.join(p.labels)}")
    return lines


def attachments(part: PreviewPart, *, confirm: bool = False) -> list[str]:
    """One block per attached file or card. ``confirm`` quotes the alt text for
    the confirmation question, like the post text."""

    def alt(text: str) -> str:
        if not text:
            return "  alt: (none)"
        return "  alt:\n" + quoted(text) if confirm else f"  alt: {text}"

    lines: list[str] = []
    for n, img in enumerate(part.images, 1):
        notes = f"; {', '.join(img.notes)}" if img.notes else ""
        lines.append(
            f"[image {n}/{len(part.images)}: {img.path}, {img.width}x{img.height}, "
            f"{human_size(img.size)}{notes}]"
        )
        lines.append(alt(img.alt))
    if part.video is not None:
        v = part.video
        lines.append(f"[video: {v.path}, {v.mime}, {human_size(v.size)}]")
        lines.append(alt(v.alt))
    if part.link_card is not None:
        c = part.link_card
        thumb = f", thumbnail {c.thumb.path}" if c.thumb else ""
        lines.append(f"[link card: {c.url}{thumb}]")
        card_text = c.title + (f"\n{c.description}" if c.description else "")
        lines.append(quoted(card_text) if confirm else f"  {c.title} | {c.description}")
    return lines


def draft_parts(parts: list[PreviewPart]) -> str:
    """The exact text and attachments of each part, for the user to confirm."""

    def body(part: PreviewPart) -> str:
        return "\n".join([quoted(part.text), *attachments(part, confirm=True)])

    if len(parts) == 1:
        return body(parts[0])
    return "\n\n".join(f"--- post {i}/{len(parts)} ---\n{body(p)}" for i, p in enumerate(parts, 1))


def preview(p: PostPreview) -> str:
    kind = "thread of " + str(len(p.parts)) + " posts" if len(p.parts) > 1 else "post"
    lines = [f"Preview of a {kind}. Nothing is published yet."]
    if p.reply_to:
        lines.append(f"Reply to: {p.reply_to}")
    if p.quote:
        lines.append(f"Quotes: {p.quote}")
    if p.langs:
        lines.append(f"Languages: {', '.join(p.langs)}")
    lines.extend(post_settings(p))
    if p.records > len(p.parts):
        lines.append(f"Writes used: {p.records} (posts plus reply and quote settings)")
    for i, part in enumerate(p.parts, 1):
        lines.append("")
        lines.append(f"--- post {i}/{len(p.parts)} ({part.graphemes}/300 characters) ---")
        lines.append(part.text)
        if part.facets:
            lines.append(f"[clickable: {', '.join(_facet(f) for f in part.facets)}]")
        lines.extend(attachments(part))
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
    "reposted": ("Reposted", "Already reposted; nothing changed."),
    "unreposted": ("Repost removed", "Not reposted; nothing changed."),
    "muted": ("Muted", "Already muted; nothing changed."),
    "unmuted": ("Unmuted", "Not muted; nothing changed."),
    "blocked": ("Blocked", "Already blocked; nothing changed."),
    "unblocked": ("Unblocked", "Not blocked; nothing changed."),
    "marked_read": ("Notifications marked as read", "Nothing to mark."),
    "bookmarked": ("Bookmarked", "Already bookmarked; nothing changed."),
    "unbookmarked": ("Bookmark removed", "Not bookmarked; nothing changed."),
    "list_created": ("List created", "You already have a list with this name; nothing changed."),
    "list_deleted": ("List deleted", "The list is already gone; nothing changed."),
    "added_to_list": ("Added to the list", "Already in the list; nothing changed."),
    "removed_from_list": ("Removed from the list", "Not in the list; nothing changed."),
    "message_sent": ("Message sent", "You sent this message just now; not sent again."),
}


def account(a: Account) -> str:
    name = f" {_u(a.display_name)}" if a.display_name else ""
    flags = [
        label
        for label, on in (
            ("you follow", a.you_follow),
            ("follows you", a.follows_you),
            ("muted", a.muted),
            ("blocked", a.you_block),
        )
        if on
    ]
    lines = [f"@{a.handle}{name}" + (f" ({', '.join(flags)})" if flags else "")]
    if a.bio:
        lines.append(_u(a.bio))
    lines.append(a.url)
    return "\n".join(lines)


def accounts(result: AccountsResult, *, empty: str = "No accounts.") -> str:
    if not result.items:
        return empty + _footer(result.next_cursor)
    body = "\n\n".join(f"[{i}] {account(a)}" for i, a in enumerate(result.items, 1))
    return f"{len(result.items)} accounts:\n\n{body}{_footer(result.next_cursor)}"


def engagement(result: EngagementResult) -> str:
    what = {"likes": "liked", "reposts": "reposted", "quotes": "quoted"}[result.kind]
    if result.kind == "quotes":
        if not result.posts:
            return f"Nobody has {what} {result.post_url} yet." + _footer(result.next_cursor)
        head = f"{len(result.posts)} posts {what} {result.post_url}:"
        return f"{head}\n\n{_posts(result.posts)}{_footer(result.next_cursor)}"
    if not result.accounts:
        return f"Nobody has {what} {result.post_url} yet." + _footer(result.next_cursor)
    body = "\n\n".join(f"[{i}] {account(a)}" for i, a in enumerate(result.accounts, 1))
    head = f"{len(result.accounts)} accounts {what} {result.post_url}:"
    return f"{head}\n\n{body}{_footer(result.next_cursor)}"


def feeds(result: FeedsResult, *, empty: str = "No feeds.") -> str:
    if not result.items:
        return empty + _footer(result.next_cursor)
    blocks: list[str] = []
    for i, f in enumerate(result.items, 1):
        likes = f" · {f.like_count} likes" if f.like_count is not None else ""
        lines = [f"[{i}] {_u(f.name) or '(no name)'} by {author(f.creator)}{likes}"]
        if f.description:
            lines.append(_u(f.description))
        lines.append(f"{f.url}  {f.uri}")
        blocks.append("\n".join(lines))
    return f"{len(result.items)} feeds:\n\n" + "\n\n".join(blocks) + _footer(result.next_cursor)


_PURPOSE = {
    "curate": "list",
    "mod": "moderation list",
    "reference": "reference list",
    "other": "list",
}


def list_line(item: ListInfo) -> str:
    count = f", {item.member_count} members" if item.member_count is not None else ""
    return f"{_u(item.name)} ({_PURPOSE[item.purpose]} by {author(item.creator)}{count})"


def lists(result: ListsResult, *, empty: str = "No lists.") -> str:
    if not result.items:
        return empty + _footer(result.next_cursor)
    blocks: list[str] = []
    for i, item in enumerate(result.items, 1):
        lines = [f"[{i}] {list_line(item)}"]
        if item.description:
            lines.append(_u(item.description))
        lines.append(f"{item.url}  {item.uri}")
        blocks.append("\n".join(lines))
    return f"{len(result.items)} lists:\n\n" + "\n\n".join(blocks) + _footer(result.next_cursor)


def list_detail(result: ListResult) -> str:
    head = [list_line(result.list)]
    if result.list.description:
        head.append(_u(result.list.description))
    head.append(f"{result.list.url}  {result.list.uri}")
    members = accounts(
        AccountsResult(items=result.members, next_cursor=result.next_cursor),
        empty="No members.",
    )
    return "\n".join(head) + "\n\nMembers: " + members


def starter_pack(sp: StarterPackInfo) -> str:
    lines = [f"Starter pack {_u(sp.name)} by {author(sp.creator)}", sp.url]
    if sp.description:
        lines.append(_u(sp.description))
    joined = [
        f"{n} {label}"
        for n, label in ((sp.joined_this_week, "joined this week"), (sp.joined_all_time, "in all"))
        if n is not None
    ]
    if joined:
        lines.append("People who joined with it: " + ", ".join(joined))
    if sp.feeds:
        lines.append("\nFeeds:")
        lines += [f"- {_u(f.name) or '(no name)'} {f.url}" for f in sp.feeds]
    if sp.members_sample:
        lines.append("\nSome of its accounts:")
        lines += [f"- {account(a)}" for a in sp.members_sample]
    if sp.list_uri:
        lines.append(f"\nAll accounts: get_list with {sp.list_uri}")
    return "\n".join(lines)


def trends(result: TrendsResult) -> str:
    if not result.items:
        return "No trending topics."
    lines: list[str] = []
    for i, t in enumerate(result.items, 1):
        meta = [m for m in (t.status, t.category) if m]
        if t.post_count is not None:
            meta.append(f"{t.post_count} posts")
        suffix = f" ({', '.join(meta)})" if meta else ""
        lines.append(f"[{i}] {_u(t.topic)}{suffix}" + (f" {t.url}" if t.url else ""))
    return "Trending on Bluesky:\n" + "\n".join(lines)


def _engagement(e: Engagement) -> str:
    return f"{e.likes} likes, {e.reposts} reposts, {e.replies} replies, {e.quotes} quotes"


def post_stats(s: PostStats) -> str:
    lines = [
        post(s.post),
        "",
        f"Engagement: {_engagement(s.engagement)} ({s.engagement.total} in all)",
    ]
    if s.age_hours is not None:
        rate = f", {s.per_hour:.1f} per hour" if s.per_hour is not None else ""
        lines.append(f"Age: {s.age_hours:.1f} hours{rate}")
    if s.your_median is not None:
        ratio = f" ({s.vs_your_median:.1f}x)" if s.vs_your_median is not None else ""
        lines.append(f"Your recent posts' median: {s.your_median:g}{ratio}")
    return "\n".join(lines)


def my_stats(s: MyStats) -> str:
    lines = [
        f"Your last {s.days} days (since {s.since:%Y-%m-%d}, times in UTC):",
        f"- {s.posts} posts, {s.replies} replies, {s.reposts} reposts",
        f"- Received: {_engagement(s.received)}",
        f"- Average engagement per post or reply: {s.average_per_post:.1f}",
    ]
    if s.followers is not None:
        lines.append(f"- Followers: {s.followers}, following: {s.following}")
    if not s.complete:
        lines.append(f"- Only the latest {s.scanned} items were read; older ones are left out.")
    if s.top_posts:
        lines.append("\nTop posts:")
        for i, t in enumerate(s.top_posts, 1):
            day = f"{t.created_at:%Y-%m-%d} " if t.created_at else ""
            lines.append(f"[{i}] {day}{t.engagement.total} · {_u(t.text)} {t.url}")
    if s.posts_by_weekday:
        days = ", ".join(f"{d} {n}" for d, n in s.posts_by_weekday.items() if n)
        lines.append(f"\nPosts by weekday: {days}")
        hours = ", ".join(f"{h:02d}h {n}" for h, n in s.posts_by_hour.items() if n)
        lines.append(f"Posts by hour: {hours}")
    if s.best_hours:
        lines.append(
            "Best hours by average engagement: " + ", ".join(f"{h:02d}h" for h in s.best_hours)
        )
    return "\n".join(lines)


def message(m: Message) -> str:
    when = f"{m.sent_at:%Y-%m-%d %H:%M} " if m.sent_at else ""
    who = "you" if m.from_me else f"@{m.sender}"
    body = "(deleted)" if m.deleted else _u(m.text)
    return f"{when}{who}: {body}"


def _members(c: Conversation) -> str:
    return ", ".join(author(a) for a in c.with_accounts) or "(only you)"


def conversations(result: ConversationsResult) -> str:
    if not result.items:
        return "No conversations." + _footer(result.next_cursor)
    blocks: list[str] = []
    for i, c in enumerate(result.items, 1):
        flags = [
            label
            for label, on in (
                (f"{c.unread} unread", c.unread),
                ("request", c.is_request),
                ("muted", c.muted),
            )
            if on
        ]
        head = f"[{i}] {_members(c)}" + (f" ({', '.join(flags)})" if flags else "")
        lines = [head, f"conversation_id: {c.id}"]
        if c.last_message:
            lines.append("Last: " + message(c.last_message))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + _footer(result.next_cursor)


def messages(result: MessagesResult) -> str:
    head = f"Conversation with {_members(result.conversation)} (newest first):"
    if not result.items:
        return head + "\nNo messages." + _footer(result.next_cursor)
    body = "\n".join(message(m) for m in result.items)
    return f"{head}\n{body}" + _footer(result.next_cursor)


CONFIRM_TEXT_LIMIT = 500
"""Characters of an existing post shown in a confirmation message."""


def excerpt(info: PostInfo) -> str:
    """An existing post's text, quoted for a confirmation question."""
    text = info.text.untrusted if info.text else "(no text)"
    text = text if len(text) <= CONFIRM_TEXT_LIMIT else text[:CONFIRM_TEXT_LIMIT] + "…"
    return quoted(text)


def write_result(r: WriteResult) -> str:
    done, unchanged = _DONE[r.action]
    head = f"{done}: {r.url or r.target}" if r.changed else unchanged
    return f"{head}\nWrites left this hour: {r.budget_left}"
