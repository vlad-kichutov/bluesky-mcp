"""The lists toolset through the in-memory MCP client."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.models import ListResult, StarterPackInfo
from bluesky_mcp.untrusted import Untrusted
from tests.fakes import ME, account, author, feed_info, list_info
from tests.test_tools_social import tool_names
from tests.test_tools_write import Env, text_of

MINE = list_info("mine")
MOD = list_info("mod", name="Spam accounts", purpose="mod")
THEIRS = list_info("theirs", by="alice", name="Alice's people")
PACK = StarterPackInfo(
    uri="at://did:plc:alice/app.bsky.graph.starterpack/sp",
    url="https://bsky.app/starter-pack/alice.bsky.social/sp",
    name=Untrusted(untrusted="MCP builders"),
    creator=author("alice"),
    list_uri=THEIRS.uri,
    members_sample=[account("bob")],
    feeds=[feed_info("mcp")],
    joined_this_week=3,
    joined_all_time=40,
)
LIST_READS = {"get_lists", "get_list", "get_starter_pack"}
LIST_WRITES = {"create_list", "add_to_list"}
LIST_FULL = {"remove_from_list", "delete_list"}


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    lists = settings.model_copy(update={"toolsets": frozenset({Toolset.CORE, Toolset.LISTS})})
    e = Env(lists, request.param, tmp_path)
    for info in (MINE, MOD, THEIRS):
        e.fake.lists[info.uri] = ListResult(list=info, members=[account("bob"), account("carol")])
    e.fake.list_items[(MINE.uri, "did:plc:bob")] = f"at://{ME.did}/app.bsky.graph.listitem/b"
    e.fake.starter_packs[PACK.uri] = PACK
    for name in ("alice", "bob", "carol", "dan"):
        e.fake.handles[f"{name}.bsky.social"] = f"did:plc:{name}"
    e.fake.handles[ME.handle] = ME.did
    return e


async def test_registration(settings: Settings) -> None:
    lists = {Toolset.CORE, Toolset.LISTS}
    read_only = await tool_names(settings, Mode.READ_ONLY, lists)
    assert read_only >= LIST_READS
    assert not read_only & (LIST_WRITES | LIST_FULL)
    write = await tool_names(settings, Mode.WRITE, lists)
    assert write >= LIST_WRITES
    assert not write & LIST_FULL
    assert await tool_names(settings, Mode.FULL, lists) >= LIST_FULL


async def test_reads(env: Env) -> None:
    mine = text_of(await env.raw("get_lists"))
    assert "2 lists:" in mine
    assert "<untrusted>Spam accounts</untrusted> (moderation list by @me.bsky.social" in mine
    assert env.fake.called("get_lists")[0]["actor"] == ME.did
    theirs = await env.call("get_lists", actor="alice.bsky.social")
    assert [x["uri"] for x in theirs["items"]] == [THEIRS.uri]

    detail = text_of(await env.raw("get_list", list=THEIRS.url, limit=1))
    assert "Members: " in detail
    assert "@bob.bsky.social" in detail
    assert "next_cursor: 1" in detail

    pack = text_of(await env.raw("get_starter_pack", starter_pack=PACK.url))
    assert "Starter pack <untrusted>MCP builders</untrusted> by @alice.bsky.social" in pack
    assert "3 joined this week, 40 in all" in pack
    assert f"get_list with {THEIRS.uri}" in pack


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_list", {"list": "https://bsky.app/profile/a.bsky.social/feed/x"}),
        ("get_starter_pack", {"starter_pack": "https://bsky.app/profile/a.bsky.social/lists/x"}),
    ],
)
async def test_reads_reject_other_references(env: Env, tool: str, args: dict[str, str]) -> None:
    async with env.client() as c:
        result = await c.call_tool(tool, args)
    assert result.is_error


async def create(env: Env, **args: Any) -> dict[str, Any]:
    async with env.client() as c:
        result = await c.call_tool("create_list", args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def test_create_list_is_idempotent_by_name(env: Env) -> None:
    created = await create(env, name="  Friends ", description="close ones")
    assert created["changed"] is True
    assert created["budget_left"] == 29
    assert env.fake.called("create_list")[0]["list_name"] == "Friends"
    again = await create(env, name="Friends")
    assert (again["changed"], again["record_uri"]) == (False, created["record_uri"])
    other_purpose = await create(env, name="Friends", purpose="mod")
    assert other_purpose["changed"] is True


async def test_add_and_remove_members(env: Env) -> None:
    added = await env.call("add_to_list", list=MINE.uri, actor="carol.bsky.social")
    assert added["changed"] is True
    assert (await env.call("add_to_list", list=MINE.uri, actor="bob.bsky.social"))[
        "changed"
    ] is False
    removed = await env.call("remove_from_list", "accept", list=MINE.uri, actor="bob.bsky.social")
    assert removed["changed"] is True
    assert env.asked[0].startswith("Remove bob.bsky.social from your list 'MCP people'?")
    absent = await env.call("remove_from_list", "accept", list=MINE.uri, actor="dan.bsky.social")
    assert absent["changed"] is False
    assert env.writes_named("add_to_list") == env.writes_named("remove_from_list") == 1


async def test_moderation_list_always_asks(env: Env) -> None:
    await env.call("add_to_list", "accept", list=MOD.uri, actor="carol.bsky.social")
    assert "This is a moderation list" in env.asked[0]
    error = await env.error("add_to_list", "decline", list=MOD.uri, actor="dan.bsky.social")
    assert "did not confirm" in error
    assert env.writes_named("add_to_list") == 1


async def test_cannot_change_someone_elses_list(env: Env) -> None:
    error = await env.error("add_to_list", list=THEIRS.url, actor="carol.bsky.social")
    assert "only your own lists" in error
    assert env.writes_named("add_to_list") == 0
    assert env.audit()[-1]["tool"] == "add_to_list"


async def test_delete_list(env: Env) -> None:
    deleted = await env.call("delete_list", "accept", list=MINE.url)
    assert deleted["changed"] is True
    assert env.asked[0].startswith("Delete your list 'MCP people' and its 2 members permanently?")
    env.fake.lists.pop(MINE.uri)
    gone = await env.call("delete_list", "accept", list=MINE.uri)
    assert gone["changed"] is False
    assert env.writes_named("delete_list") == 1


async def test_delete_list_refused_when_declined(env: Env) -> None:
    await env.error("delete_list", "decline", list=MINE.uri)
    assert env.writes_named("delete_list") == 0
