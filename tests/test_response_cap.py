"""The cap on the size of a whole read result."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp.types import CallToolResult, TextContent

from bluesky_mcp.config import ConfigError, Mode, Settings, load_settings
from bluesky_mcp.models import Embed, Post, PostsResult, ThreadNode, ThreadResult
from bluesky_mcp.render import posts as render_posts
from bluesky_mcp.tools.common import tool_result
from bluesky_mcp.tools.response_cap import fit, size_of
from bluesky_mcp.untrusted import untrusted
from tests.fakes import post
from tests.test_tools_write import Env, text_of

CAP = 48 * 1024


def heavy(rkey: str, by: str = "alice") -> Post:
    """A post near the per-field caps: long text and four long alt texts."""
    alts = [untrusted("a" * 1000) for _ in range(4)]
    return post(rkey, by, "word " * 60).model_copy(update={"embed": Embed(image_alts=alts)})


def size(result: CallToolResult) -> int:
    assert result.structured_content is not None
    return size_of(text_of(result), result.structured_content)


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    return Env(settings, request.param, tmp_path)


async def test_small_results_are_untouched(env: Env) -> None:
    env.fake.search_results = [post(f"p{i}") for i in range(5)]
    result = await env.raw("search_posts", query="mcp")
    assert "Cut to fit" not in text_of(result)
    assert result.structured_content is not None
    assert len(result.structured_content["items"]) == 5


async def test_a_large_page_is_cut_and_says_so(env: Env) -> None:
    env.fake.search_results = [heavy(f"p{i}") for i in range(120)]
    result = await env.raw("search_posts", query="mcp", limit=50, verbosity="full")
    assert not result.is_error
    assert size(result) <= CAP
    data = result.structured_content
    assert data is not None
    kept = len(data["items"])
    assert 0 < kept < 50
    # The API cursor would skip the dropped posts, so it is not offered.
    assert "next_cursor" not in data
    assert f"[Cut to fit 48 KB: showing {kept} of 50 items." in text_of(result)


async def test_a_thread_keeps_its_parents(env: Env) -> None:
    root, target = post("root", "bob"), post("t", "alice")
    replies = [ThreadNode(post=heavy(f"r{i}", f"u{i}")) for i in range(100)]
    env.fake.threads[target.uri] = ThreadResult(
        parents=[root], thread=ThreadNode(post=target, replies=replies)
    )
    result = await env.raw("get_thread", post=target.uri, verbosity="full")
    assert size(result) <= CAP
    data = result.structured_content
    assert data is not None
    assert [p["uri"] for p in data["parents"]] == [root.uri]
    assert 0 < len(data["thread"]["replies"]) < 100
    assert "Cut to fit" in text_of(result)


async def test_the_cap_is_configurable(settings: Settings, tmp_path: Path) -> None:
    small = settings.model_copy(update={"max_response_kb": 8})
    env = Env(small, "auto", tmp_path)
    env.fake.search_results = [heavy(f"p{i}") for i in range(20)]
    result = await env.raw("search_posts", query="mcp", limit=20, verbosity="full")
    assert size(result) <= 8 * 1024
    assert "Cut to fit 8 KB" in text_of(result)


def test_the_cap_has_bounds() -> None:
    with pytest.raises(ConfigError, match="BLUESKY_MAX_RESPONSE_KB"):
        load_settings({"BLUESKY_MAX_RESPONSE_KB": "4"})
    assert load_settings({"BLUESKY_MAX_RESPONSE_KB": "64"}).max_response_kb == 64


def test_fit_cuts_the_longest_list_first() -> None:
    page = PostsResult(items=[heavy(f"p{i}") for i in range(40)], next_cursor="c")
    cut, text = fit(page, render_posts, 16 * 1024)
    assert size_of(text, cut.model_dump(mode="json", exclude_none=True)) <= 16 * 1024
    assert cut.next_cursor is None
    assert cut.items == page.items[: len(cut.items)]  # dropped from the end


def test_write_results_are_never_cut() -> None:
    page = PostsResult(items=[heavy(f"p{i}") for i in range(40)])
    result = tool_result(page, render_posts, cap=False)
    assert result.structured_content is not None
    assert len(result.structured_content["items"]) == 40
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert "Cut to fit" not in block.text


async def test_previews_are_not_cut(settings: Settings, tmp_path: Path) -> None:
    tight = settings.model_copy(update={"mode": Mode.WRITE, "max_response_kb": 8})
    env = Env(tight, "auto", tmp_path)
    long = " ".join(f"sentence number {i} of a long thread about MCP." for i in range(120))
    result = await env.raw("prepare_post", text=long)
    assert not result.is_error, text_of(result)
    assert size(result) > 8 * 1024
    assert "Cut to fit" not in text_of(result)


def test_fit_stops_when_nothing_is_left_to_cut(caplog: pytest.LogCaptureFixture) -> None:
    page = PostsResult(items=[post("p1")], next_cursor="c")
    cut, text = fit(page, render_posts, 10)  # smaller than even an empty page
    assert cut.items == []
    assert "showing 0 of 1 items" in text
    assert "result over the size cap" in caplog.text
