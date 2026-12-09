"""The analytics toolset: the arithmetic, and the tools through the MCP client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.models import Post, ThreadNode, ThreadResult
from bluesky_mcp.tools.analytics import MAX_SCANNED, summarize
from tests.fakes import ME, author, post, profile
from tests.test_tools_social import tool_names
from tests.test_tools_write import Env, text_of

MONDAY_NOON = datetime(2026, 12, 7, 12, tzinfo=UTC)


def mine(rkey: str, when: datetime, likes: int = 0, *, reply: bool = False) -> Post:
    p = post(
        rkey,
        "me",
        f"post {rkey}",
        reply_to="at://did:plc:x/app.bsky.feed.post/r" if reply else None,
    )
    return p.model_copy(
        update={"created_at": when, "indexed_at": when, "like_count": likes, "reply_count": 0}
    )


def test_summarize() -> None:
    now = MONDAY_NOON
    repost = post("rp", "bob", reposted_by=author("me"))
    items = [
        mine("a", now - timedelta(hours=1), likes=10),  # Mon 11h
        repost,
        mine("b", now - timedelta(days=1, hours=1), likes=4, reply=True),  # Sun 11h
        mine("c", now - timedelta(days=2), likes=1),  # Sat 12h
        mine("d", now - timedelta(days=3), likes=3),  # Fri 12h
        mine("old", now - timedelta(days=40), likes=99),
    ]
    stats = summarize(items, days=30, now=now, complete=True)
    assert (stats.posts, stats.replies, stats.reposts) == (3, 1, 1)
    assert stats.received.likes == 18
    assert stats.average_per_post == 4.5
    assert [t.url.rsplit("/", 1)[-1] for t in stats.top_posts] == ["a", "b", "d", "c"]
    assert stats.posts_by_weekday == {
        "Mon": 1,
        "Tue": 0,
        "Wed": 0,
        "Thu": 0,
        "Fri": 1,
        "Sat": 1,
        "Sun": 1,
    }
    assert (stats.posts_by_hour[11], stats.posts_by_hour[12]) == (2, 2)
    assert stats.best_hours == [11, 12]  # 7 vs 2 on average
    assert stats.scanned == 6


def test_summarize_empty() -> None:
    stats = summarize([], days=7, now=MONDAY_NOON, complete=True)
    assert (stats.posts, stats.average_per_post, stats.top_posts, stats.best_hours) == (
        0,
        0.0,
        [],
        [],
    )


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    analytics = settings.model_copy(
        update={"toolsets": frozenset({Toolset.CORE, Toolset.ANALYTICS})}
    )
    e = Env(analytics, request.param, tmp_path)
    e.fake.profiles["me"] = profile("me", followers_count=120, follows_count=80)
    return e


async def test_registration(settings: Settings) -> None:
    names = await tool_names(settings, Mode.READ_ONLY, {Toolset.CORE, Toolset.ANALYTICS})
    assert {"get_my_stats", "get_post_stats"} <= names


async def test_my_stats_reads_back_to_the_period(env: Env) -> None:
    feed = [post(f"p{i}", "me", age=timedelta(days=i)) for i in range(150)]
    env.fake.author_feeds[ME.did] = feed
    data = await env.call("get_my_stats", days=7)
    assert data["posts"] == 7  # ages 0 to 6 days; the one 7 days old is just outside
    assert data["followers"] == 120
    assert data["complete"] is True
    assert len(env.fake.called("get_author_feed")) == 1  # stopped after the first page
    text = text_of(await env.raw("get_my_stats", days=7))
    assert "Your last 7 days" in text
    assert "Followers: 120, following: 80" in text


async def test_my_stats_is_bounded(env: Env) -> None:
    env.fake.author_feeds[ME.did] = [
        post(f"p{i}", "me", age=timedelta(minutes=i)) for i in range(MAX_SCANNED + 50)
    ]
    data = await env.call("get_my_stats", days=90)
    assert (data["scanned"], data["complete"]) == (MAX_SCANNED, False)
    assert "Only the latest 500 items were read" in text_of(await env.raw("get_my_stats"))


async def test_post_stats_compares_your_own_post(env: Env) -> None:
    target = post("t", "me", "my post", age=timedelta(hours=10)).model_copy(
        update={"like_count": 30, "reply_count": 0}
    )
    env.fake.threads[target.uri] = ThreadResult(parents=[], thread=ThreadNode(post=target))
    env.fake.author_feeds[ME.did] = [
        target,
        *(
            post(f"r{i}", "me").model_copy(update={"like_count": 5, "reply_count": 0})
            for i in range(3)
        ),
    ]
    data = await env.call("get_post_stats", post=target.uri)
    assert data["engagement"]["likes"] == 30
    assert (data["per_hour"], data["your_median"], data["vs_your_median"]) == (3.0, 5, 6.0)
    text = text_of(await env.raw("get_post_stats", post=target.uri))
    assert "Engagement: 30 likes, 0 reposts, 0 replies, 0 quotes (30 in all)" in text
    assert "Your recent posts' median: 5 (6.0x)" in text


async def test_post_stats_of_someone_else(env: Env) -> None:
    other = post("o", "bob")
    env.fake.threads[other.uri] = ThreadResult(parents=[], thread=ThreadNode(post=other))
    data = await env.call("get_post_stats", post=other.uri)
    assert "your_median" not in data
    assert not env.fake.called("get_author_feed")
