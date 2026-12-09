"""The social toolset through the in-memory MCP client."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp import Client

from bluesky_mcp.bluesky import NotFoundError
from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.server import build_server
from tests.fakes import ME, FakeBluesky, account, actor_info, post, post_info
from tests.test_tools_write import BOB_POST, Env, text_of

SOCIAL_READS = {"get_followers", "get_post_engagement", "search_users", "get_suggested_users"}
SOCIAL_WRITES = {"repost_post", "mute_user", "unmute_user", "mark_notifications_read"}
SOCIAL_FULL = {"unrepost_post", "block_user", "unblock_user"}


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    social = settings.model_copy(update={"toolsets": frozenset({Toolset.CORE, Toolset.SOCIAL})})
    e = Env(social, request.param, tmp_path)
    e.fake.actor_infos.update(
        {
            "muted": actor_info("muted", muted=True),
            "blocked": actor_info("blocked", blocked=True),
        }
    )
    e.fake.post_infos[REPOSTED.uri] = REPOSTED
    e.fake.handles.update(
        {"muted.bsky.social": "did:plc:muted", "blocked.bsky.social": "did:plc:blocked"}
    )
    return e


REPOSTED = post_info("rp", "carol", "already reposted", reposted=True)


async def tool_names(settings: Settings, mode: Mode, toolsets: set[Toolset]) -> set[str]:
    configured = settings.model_copy(update={"mode": mode, "toolsets": frozenset(toolsets)})
    async with Client(build_server(configured, client=FakeBluesky())) as c:
        return {t.name for t in (await c.list_tools()).tools}


async def test_toolset_and_mode_decide_what_is_registered(settings: Settings) -> None:
    core = await tool_names(settings, Mode.FULL, {Toolset.CORE})
    assert not core & (SOCIAL_READS | SOCIAL_WRITES | SOCIAL_FULL)
    social = {Toolset.CORE, Toolset.SOCIAL}
    read_only = await tool_names(settings, Mode.READ_ONLY, social)
    assert read_only >= SOCIAL_READS
    assert not read_only & (SOCIAL_WRITES | SOCIAL_FULL)
    write = await tool_names(settings, Mode.WRITE, social)
    assert write >= SOCIAL_READS | SOCIAL_WRITES
    assert not write & SOCIAL_FULL
    assert await tool_names(settings, Mode.FULL, social) >= SOCIAL_FULL


async def test_instructions_mention_social_writes(settings: Settings) -> None:
    social = settings.model_copy(update={"toolsets": frozenset({Toolset.SOCIAL})})
    server = build_server(social, client=FakeBluesky())
    assert "repost, mute or block" in (server.instructions or "")


# --- reads ------------------------------------------------------------------------------


async def test_followers_following_and_known(env: Env) -> None:
    env.fake.follow_lists = {
        "followers:did:plc:bob": [account("ann", follows_you=True), account("cid")],
        "following:did:plc:bob": [account("dan", you_follow=True)],
        "known_followers:did:plc:bob": [account("eve")],
    }
    result = await env.raw("get_followers", actor="bob.bsky.social", limit=1)
    text = text_of(result)
    assert "@ann.bsky.social <untrusted>Ann</untrusted> (follows you)" in text
    assert "<untrusted>I post about MCP</untrusted>" in text
    assert "next_cursor: 1" in text
    following = await env.call("get_followers", actor="did:plc:bob", which="following")
    assert following["items"][0]["you_follow"] is True
    known = await env.call("get_followers", actor="bob.bsky.social", which="known_followers")
    assert known["items"][0]["handle"] == "eve.bsky.social"


async def test_post_engagement(env: Env) -> None:
    env.fake.likes[BOB_POST.uri] = [account("ann")]
    env.fake.reposts[BOB_POST.uri] = [account("cid"), account("dan")]
    env.fake.quotes[BOB_POST.uri] = [post("q1", "eve", "so true")]
    likes = await env.raw("get_post_engagement", post=BOB_POST.url)
    did_url = "https://bsky.app/profile/did:plc:bob/post/p1"
    assert f"1 accounts liked {did_url}" in text_of(likes)
    reposts = await env.call("get_post_engagement", post=BOB_POST.uri, kind="reposts")
    assert [a["handle"] for a in reposts["accounts"]] == ["cid.bsky.social", "dan.bsky.social"]
    quotes = await env.raw("get_post_engagement", post=BOB_POST.uri, kind="quotes")
    assert "<untrusted>so true</untrusted>" in text_of(quotes)
    assert quotes.structured_content is not None
    assert "embed" not in quotes.structured_content["posts"][0]  # compact


async def test_engagement_nobody_yet(env: Env) -> None:
    result = await env.raw("get_post_engagement", post=BOB_POST.uri, kind="quotes")
    assert "Nobody has quoted https://bsky.app/profile/did:plc:bob/post/p1 yet." in text_of(result)


async def test_search_and_suggestions(env: Env) -> None:
    env.fake.users = [account("ann"), account("cid")]
    found = await env.call("search_users", query="mcp", limit=1)
    assert len(found["items"]) == 1
    await env.call("get_suggested_users", similar_to="bob.bsky.social", limit=5)
    await env.call("get_suggested_users")
    assert [c["actor"] for c in env.fake.called("get_suggested_users")] == ["did:plc:bob", None]
    env.fake.users = []
    assert "No accounts found." in text_of(await env.raw("search_users", query="zzz"))


# --- writes ---------------------------------------------------------------------------


async def test_repost_and_already_reposted(env: Env) -> None:
    data = await env.call("repost_post", post=BOB_POST.url)
    assert data["changed"] is True
    assert data["budget_left"] == 29
    again = await env.call("repost_post", post=REPOSTED.uri)
    assert again["changed"] is False
    assert env.writes_named("repost") == 1
    assert [e["tool"] for e in env.audit()] == ["repost_post"]


async def test_unrepost_asks_first(env: Env) -> None:
    data = await env.call("unrepost_post", "accept", post=REPOSTED.uri)
    assert data["changed"] is True
    assert env.asked[0].startswith("Remove your repost of this post by @carol.bsky.social?")
    assert "│ already reposted" in env.asked[0]
    nothing = await env.call("unrepost_post", "accept", post=BOB_POST.uri)
    assert nothing["changed"] is False
    assert len(env.asked) == 1


async def test_unrepost_declined(env: Env) -> None:
    error = await env.error("unrepost_post", "decline", post=REPOSTED.uri)
    assert "did not confirm" in error
    assert env.writes_named("unrepost") == 0


async def test_mute_is_private_and_free(env: Env) -> None:
    data = await env.call("mute_user", actor="bob.bsky.social")
    assert data["changed"] is True
    assert data["budget_left"] == 30  # no public record
    assert (await env.call("mute_user", actor="muted.bsky.social"))["changed"] is False
    assert (await env.call("unmute_user", actor="muted.bsky.social"))["changed"] is True
    assert (await env.call("unmute_user", actor="bob.bsky.social"))["changed"] is False
    assert [e["tool"] for e in env.audit()] == ["mute_user", "unmute_user"]
    assert env.asked == []


async def test_cannot_mute_or_block_yourself(env: Env) -> None:
    env.fake.handles["me.bsky.social"] = ME.did
    assert "cannot mute yourself" in await env.error("mute_user", actor="me.bsky.social")
    assert "cannot block yourself" in await env.error("block_user", "accept", actor=ME.did)
    assert [e["result"] for e in env.audit()] == ["refused", "refused"]


async def test_block_explains_and_asks(env: Env) -> None:
    data = await env.call("block_user", "accept", actor="bob.bsky.social")
    assert data["changed"] is True
    assert data["record_uri"] == f"at://{ME.did}/app.bsky.graph.block/b1"
    assert env.asked[0].startswith("Block @bob.bsky.social?")
    assert "Blocks are public" in env.asked[0]
    again = await env.call("block_user", "accept", actor="blocked.bsky.social")
    assert again["changed"] is False


async def test_block_without_elicitation_is_refused_when_target_changed(env: Env) -> None:
    # The resolver could not look the account up, so nobody was asked; the body
    # finds a blockable account and refuses rather than block unconfirmed.
    env.fake.actor_infos.pop("bob")
    calls = 0
    real = env.fake.get_actor_info

    async def flaky(actor: str) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise NotFoundError("not indexed yet")
        return actor_info("bob")

    env.fake.get_actor_info = flaky  # type: ignore[method-assign,assignment]
    try:
        error = await env.error("block_user", "accept", actor="did:plc:bob")
    finally:
        env.fake.get_actor_info = real
    assert "changed while this call was being prepared" in error
    assert env.writes_named("block") == 0


async def test_unblock(env: Env) -> None:
    data = await env.call("unblock_user", "accept", actor="blocked.bsky.social")
    assert data["changed"] is True
    assert env.asked == [
        "Unblock @blocked.bsky.social?\nhttps://bsky.app/profile/blocked.bsky.social"
    ]
    assert (await env.call("unblock_user", "accept", actor="bob.bsky.social"))["changed"] is False


async def test_mark_notifications_read(env: Env) -> None:
    data = await env.call("mark_notifications_read")
    assert data["action"] == "marked_read"
    assert env.writes_named("mark_notifications_read") == 1


async def test_strict_mode_asks_for_safe_social_writes(env: Env) -> None:
    env.configure(strict=True)
    await env.call("repost_post", "accept", post=BOB_POST.uri)
    await env.call("mute_user", "accept", actor="bob.bsky.social")
    await env.call("mark_notifications_read", "accept")
    assert [q.split("\n")[0] for q in env.asked] == [
        "Repost this post by @bob.bsky.social?",
        "Mute @bob.bsky.social? Only you will notice.",
        "Mark all your notifications as read?",
    ]
    assert "cannot ask" in await env.error("repost_post", post=BOB_POST.uri)
