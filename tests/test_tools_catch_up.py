"""catch_up through the in-memory MCP client."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.models import Notification
from bluesky_mcp.render import CATCH_UP_TEXT
from tests.fakes import ME, notification, post
from tests.test_tools_social import tool_names
from tests.test_tools_write import Env, text_of

MY_POST = f"at://{ME.did}/app.bsky.feed.post/mine"
OTHER_POST = f"at://{ME.did}/app.bsky.feed.post/other"


def reaction(rkey: str, type_: str, by: str, subject: str, hours: float = 1) -> Notification:
    return notification(rkey, type_, by, None, age=timedelta(hours=hours)).model_copy(
        update={"subject_uri": subject}
    )


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    e = Env(settings, request.param, tmp_path)
    e.fake.notifications = [
        notification("m1", "mention", "bob", "are you coming? " + "x" * 400),
        notification("r1", "reply", "carol", "nice post"),
        notification("q1", "quote", "dan", "quoting you"),
        notification("f1", "follow", "erin", None),
        notification("f2", "follow", "fred", None),
        reaction("l1", "like", "gus", MY_POST),
        reaction("l2", "like", "hal", MY_POST),
        reaction("p1", "repost", "ivy", MY_POST),
        reaction("l3", "like", "jo", OTHER_POST),
        notification("old", "mention", "kim", "too old", age=timedelta(days=3)),
    ]
    e.fake.author_feeds[ME.did] = [
        post("myreply", "me", "on my way", reply_to=e.fake.notifications[1].uri)
    ]
    quiet = post("quiet", "lee").model_copy(update={"like_count": 0, "reply_count": 0})
    busy = post("busy", "max").model_copy(update={"like_count": 50})
    mine = post("selfie", "me").model_copy(update={"like_count": 99})
    stale = post("stale", "ned", age=timedelta(days=2)).model_copy(update={"like_count": 500})
    e.fake.timeline = [quiet, busy, mine, stale]
    return e


async def test_registered_in_core_read_only(settings: Settings) -> None:
    assert "catch_up" in await tool_names(settings, Mode.READ_ONLY, {Toolset.CORE})


async def test_catch_up(env: Env) -> None:
    data = await env.call("catch_up", since="24h")
    assert [n["uri"].rsplit("/", 1)[-1] for n in data["to_answer"]] == ["m1", "q1"]
    assert (data["to_answer_total"], data["answered"]) == (2, 1)
    assert [a["handle"] for a in data["new_followers"]] == ["erin.bsky.social", "fred.bsky.social"]
    assert (data["likes"], data["reposts"]) == (3, 1)
    assert [(r["likes"], r["reposts"]) for r in data["top_reacted"]] == [(2, 1), (1, 0)]
    assert data["top_reacted"][0]["url"] == "https://bsky.app/profile/me.bsky.social/post/mine"
    highlights = [p["url"].rsplit("/", 1)[-1] for p in data["timeline_highlights"]]
    assert highlights == ["busy", "quiet"]  # not mine, not older than since
    assert (data["timeline_scanned"], data["truncated"]) == (3, False)


async def test_text_is_short_and_contained(env: Env) -> None:
    text = text_of(await env.raw("catch_up"))
    assert "To answer (2; 1 already answered):" in text
    assert "New followers (2): @erin.bsky.social, @fred.bsky.social" in text
    assert "Likes: 3, reposts: 1." in text
    mention = next(line for line in text.splitlines() if "mention from @bob" in line)
    assert len(mention) < CATCH_UP_TEXT + 100
    assert mention.endswith("…</untrusted>")


async def test_busy_period_is_bounded(env: Env) -> None:
    # Newest first, as Bluesky lists them: 40 follows, then 300 mentions.
    env.fake.notifications = [notification(f"f{i}", "follow", f"v{i}", None) for i in range(40)] + [
        notification(f"m{i}", "mention", f"u{i}", "hello " * 80, age=timedelta(minutes=i))
        for i in range(300)
    ]
    env.fake.timeline = [post(f"t{i}", f"w{i}", "news " * 60) for i in range(400)]
    data = await env.call("catch_up", since="7d")
    assert len(data["to_answer"]) == 10
    assert len(data["new_followers"]) == 10
    assert len(data["timeline_highlights"]) == 5
    assert data["truncated"] is True
    text = text_of(await env.raw("catch_up", since="7d"))
    assert "find_unanswered_mentions lists them all" in text
    assert len(text) < 6_000


async def test_quiet_period(env: Env) -> None:
    env.fake.notifications = []
    env.fake.timeline = []
    text = text_of(await env.raw("catch_up", since="1h"))
    assert "Nothing to answer (0 already answered)." in text
    assert "Likes: 0, reposts: 0." in text
    assert not env.fake.called("get_author_feed")


async def test_bad_since(env: Env) -> None:
    assert "since" in await env.error("catch_up", since="yesterday")
