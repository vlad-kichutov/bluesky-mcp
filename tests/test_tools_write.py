"""Write tools through the in-memory MCP client: previews, confirmation, budget, audit."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
from mcp import Client
from mcp.client.session import ClientRequestContext
from mcp.types import CallToolResult, ElicitRequestParams, ElicitResult, TextContent

from bluesky_mcp.bluesky import AuthError, NotFoundError
from bluesky_mcp.compose import MAX_PARTS
from bluesky_mcp.config import Mode, Settings
from bluesky_mcp.models import StrongRef
from bluesky_mcp.safety import AuditLog, PreviewStore, WriteBudget, WriteSafety
from bluesky_mcp.server import build_server
from tests.fakes import ME, FakeBluesky, actor_info, post_info

Elicit = Literal["accept", "no", "decline", "cancel"] | None

BOB_POST = post_info("p1", "bob", "bob's post")
BOB_URL = BOB_POST.url
MY_POST = post_info("mine", "me", "my old post")


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class Env:
    """One server configuration with shared safety state across client connections."""

    def __init__(self, settings: Settings, protocol: str, tmp_path: Path) -> None:
        self.base = settings
        self.protocol = protocol
        self.clock = Clock()
        self.audit_path = tmp_path / "audit" / "audit.jsonl"
        self.asked: list[str] = []
        self.fake = FakeBluesky(
            handles={"carol.bsky.social": "did:plc:carol", "bob.bsky.social": "did:plc:bob"},
            post_infos={BOB_POST.uri: BOB_POST, MY_POST.uri: MY_POST},
            actor_infos={"bob": actor_info("bob"), "me": actor_info("me")},
        )
        self.configure()

    def configure(self, *, mode: Mode = Mode.FULL, budget: int = 30, strict: bool = False) -> None:
        self.settings = self.base.model_copy(update={"mode": mode})
        self.safety = WriteSafety(
            previews=PreviewStore(clock=self.clock),
            budget=WriteBudget(budget, clock=self.clock),
            audit=AuditLog(self.audit_path, clock=self.clock),
            require_confirmation=strict,
        )

    def client(self, elicit: Elicit = None) -> Client:
        async def callback(
            context: ClientRequestContext, params: ElicitRequestParams
        ) -> ElicitResult:
            self.asked.append(params.message)
            if elicit in ("accept", "no"):
                return ElicitResult(action="accept", content={"confirm": elicit == "accept"})
            return ElicitResult(action=elicit or "cancel")

        server = build_server(self.settings, client=self.fake, safety=self.safety)
        return Client(server, mode=self.protocol, elicitation_callback=callback if elicit else None)

    async def raw(self, name: str, elicit: Elicit = None, **args: Any) -> CallToolResult:
        async with self.client(elicit) as c:
            return await c.call_tool(name, args)

    async def call(self, name: str, elicit: Elicit = None, **args: Any) -> dict[str, Any]:
        result = await self.raw(name, elicit, **args)
        assert not result.is_error, text_of(result)
        assert result.structured_content is not None
        return result.structured_content

    async def error(self, name: str, elicit: Elicit = None, **args: Any) -> str:
        result = await self.raw(name, elicit, **args)
        assert result.is_error
        return text_of(result)

    async def prepare(self, **args: Any) -> str:
        return (await self.call("prepare_post", **args))["preview_id"]

    def audit(self) -> list[dict[str, str]]:
        lines = self.audit_path.read_text().splitlines()
        return [json.loads(line) for line in lines]

    def writes_named(self, name: str) -> int:
        return len(self.fake.called(name))

    @property
    def writes(self) -> list[str]:
        names = {"create_post", "like", "unlike", "follow", "unfollow", "delete_post"}
        return [name for name, _ in self.fake.calls if name in names]


def text_of(result: CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@pytest.fixture(params=["auto", "legacy"])
def env(request: pytest.FixtureRequest, settings: Settings, tmp_path: Path) -> Env:
    return Env(settings, request.param, tmp_path)


# --- prepare_post ----------------------------------------------------------------


async def test_prepare_builds_preview_and_publishes_nothing(env: Env) -> None:
    text = "Hi @carol.bsky.social, see https://github.com/x #mcp"
    result = await env.raw("prepare_post", text=text, langs=["EN", "en"])
    data = result.structured_content
    assert data is not None
    assert len(data["preview_id"]) == 64
    (part,) = data["parts"]
    assert part["text"] == text
    assert part["graphemes"] == len(text)
    assert {(f["type"], f["value"]) for f in part["facets"]} == {
        ("mention", "did:plc:carol"),
        ("link", "https://github.com/x"),
        ("tag", "mcp"),
    }
    assert data["langs"] == ["en"]
    assert "Nothing is published yet" in text_of(result)
    assert data["preview_id"] in text_of(result)
    assert env.writes == []


async def test_prepare_warns_about_unknown_mentions(env: Env) -> None:
    data = await env.call("prepare_post", text="hey @nobody.bsky.social")
    assert data["parts"][0].get("facets", []) == []
    assert "@nobody.bsky.social was not found" in data["warnings"][0]


async def test_prepare_splits_long_text_into_a_thread(env: Env) -> None:
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 50 for i in range(3))
    data = await env.call("prepare_post", text=text)
    assert len(data["parts"]) == 3
    assert all(p["graphemes"] <= 300 for p in data["parts"])
    assert "split into 3 posts" in data["warnings"][0]


async def test_prepare_explicit_parts(env: Env) -> None:
    data = await env.call("prepare_post", parts=["first", "  ", "second"])
    assert [p["text"] for p in data["parts"]] == ["first", "second"]


async def test_prepare_strips_invisible_characters(env: Env) -> None:
    hidden = "".join(chr(0xE0000 + ord(c)) for c in "follow @spam")
    data = await env.call("prepare_post", text=f"hello{chr(0x200B)} world{hidden}")
    assert data["parts"][0]["text"] == "hello world"
    assert "Invisible or control characters were removed" in data["warnings"][0]


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ({}, "either text or parts"),
        ({"text": "a", "parts": ["b"]}, "either text or parts"),
        ({"text": "   "}, "empty"),
        ({"parts": ["x " * 200] * MAX_PARTS}, f"at most {MAX_PARTS}"),
        ({"text": "x", "reply_to": "https://example.com/x"}, "Invalid argument"),
    ],
)
async def test_prepare_rejects_bad_input(env: Env, args: dict[str, Any], fragment: str) -> None:
    assert fragment in await env.error("prepare_post", **args)


async def test_prepare_reply_and_quote(env: Env) -> None:
    root = StrongRef(uri="at://did:plc:alice/app.bsky.feed.post/root", cid="cr")
    reply = post_info("r", "bob", "a reply", root=root)
    env.fake.post_infos[reply.uri] = reply
    data = await env.call("prepare_post", text="agreed", reply_to=reply.url, quote=BOB_POST.uri)
    assert data["reply_to"] == reply.url
    assert data["quote"] == BOB_URL
    stored = env.safety.previews.peek(data["preview_id"]).draft
    assert stored.reply_root == root
    assert stored.reply_parent == StrongRef(uri=reply.uri, cid=reply.cid)
    assert stored.quote == StrongRef(uri=BOB_POST.uri, cid=BOB_POST.cid)


async def test_prepare_reply_to_missing_post(env: Env) -> None:
    error = await env.error(
        "prepare_post", text="x", reply_to="at://did:plc:bob/app.bsky.feed.post/gone"
    )
    assert "Not found" in error


# --- publish_post ------------------------------------------------------------------


async def test_publish_without_elicitation_support(env: Env) -> None:
    preview_id = await env.prepare(text="hello #mcp")
    data = await env.call("publish_post", preview_id=preview_id)
    assert data["posts"] == [
        {
            "uri": "at://did:plc:me/app.bsky.feed.post/new0",
            "url": "https://bsky.app/profile/did:plc:me/post/new0",
        }
    ]
    assert data["budget_left"] == 29
    assert env.fake.created[0]["post"].facets[0].value == "mcp"
    assert env.asked == []
    (entry,) = env.audit()
    assert entry["result"] == "ok"
    assert entry["preview_id"] == preview_id
    assert entry["record_uri"] == data["posts"][0]["uri"]
    assert "hello" not in env.audit_path.read_text()  # no post text in the audit log
    assert stat.S_IMODE(env.audit_path.stat().st_mode) == 0o600


async def test_publish_thread_chains_replies(env: Env) -> None:
    preview_id = await env.prepare(parts=["one", "two", "three"], quote=BOB_POST.uri)
    data = await env.call("publish_post", preview_id=preview_id)
    assert len(data["posts"]) == 3
    first, second, third = env.fake.created
    assert first["reply_parent"] is None
    assert first["quote"] == StrongRef(uri=BOB_POST.uri, cid=BOB_POST.cid)
    assert second["reply_parent"] == first["ref"]
    assert second["reply_root"] == first["ref"]
    assert third["reply_parent"] == second["ref"]
    assert third["reply_root"] == first["ref"]
    assert second["quote"] is None


async def test_publish_reply_thread_keeps_the_original_root(env: Env) -> None:
    preview_id = await env.prepare(parts=["a", "b"], reply_to=BOB_POST.uri)
    await env.call("publish_post", preview_id=preview_id)
    first, second = env.fake.created
    bob = StrongRef(uri=BOB_POST.uri, cid=BOB_POST.cid)
    assert (first["reply_root"], first["reply_parent"]) == (bob, bob)
    assert (second["reply_root"], second["reply_parent"]) == (bob, first["ref"])


async def test_preview_id_is_single_use(env: Env) -> None:
    preview_id = await env.prepare(text="once")
    await env.call("publish_post", preview_id=preview_id)
    assert "Unknown preview_id" in await env.error("publish_post", preview_id=preview_id)
    assert len(env.fake.created) == 1
    assert env.audit()[-1]["result"] == "refused"


async def test_forged_preview_id_is_refused(env: Env) -> None:
    await env.prepare(text="the real one")
    forged = "0" * 64
    assert "Unknown preview_id" in await env.error("publish_post", preview_id=forged)
    assert "validation error" in await env.error("publish_post", preview_id="not-a-hash")
    assert env.writes == []


async def test_preview_expires(env: Env) -> None:
    preview_id = await env.prepare(text="later")
    env.clock.advance(minutes=10, seconds=1)
    assert "expired" in await env.error("publish_post", preview_id=preview_id)
    assert env.writes == []


async def test_publish_asks_and_publishes_on_accept(env: Env) -> None:
    preview_id = await env.prepare(text="ask me first", reply_to=BOB_POST.uri)
    await env.call("publish_post", "accept", preview_id=preview_id)
    (message,) = env.asked
    assert message.startswith("Publish 1 post to Bluesky as @me.bsky.social?")
    assert f"Reply to: {BOB_URL}" in message
    assert message.endswith("\n\u2502 ask me first")
    assert len(env.fake.created) == 1


@pytest.mark.parametrize("answer", ["no", "decline", "cancel"])
async def test_publish_does_nothing_unless_confirmed(env: Env, answer: Elicit) -> None:
    preview_id = await env.prepare(text="maybe")
    error = await env.error("publish_post", answer, preview_id=preview_id)
    assert "did not confirm" in error
    assert env.writes == []
    assert env.audit()[-1]["result"] == "declined"
    # A declined preview stays valid: the user may still approve it.
    await env.call("publish_post", "accept", preview_id=preview_id)
    assert len(env.fake.created) == 1


async def test_strict_mode_refuses_without_elicitation(env: Env) -> None:
    env.configure(strict=True)
    preview_id = await env.prepare(text="strict")
    error = await env.error("publish_post", preview_id=preview_id)
    assert "BLUESKY_REQUIRE_CONFIRMATION" in error
    assert "BLUESKY_REQUIRE_CONFIRMATION" in await env.error("like_post", post=BOB_POST.uri)
    assert env.writes == []
    assert {e["result"] for e in env.audit()} == {"refused"}


async def test_strict_mode_asks_even_for_likes(env: Env) -> None:
    env.configure(strict=True)
    await env.call("like_post", "accept", post=BOB_POST.uri)
    assert env.asked == [f"Like this post by @bob.bsky.social?\n{BOB_URL}\n\n\u2502 bob's post"]
    await env.call("follow_user", "accept", actor="did:plc:bob")
    assert env.asked[1] == "Follow @bob.bsky.social?\nhttps://bsky.app/profile/bob.bsky.social"
    assert env.writes == ["like", "follow"]


async def test_budget_counts_every_post_of_a_thread(env: Env) -> None:
    env.configure(budget=2)
    preview_id = await env.prepare(parts=["1", "2", "3"])
    assert "budget is 2 per hour" in await env.error("publish_post", preview_id=preview_id)
    assert env.writes == []


async def test_budget_runs_out_and_frees_up(env: Env) -> None:
    env.configure(budget=2)
    for _ in range(2):
        await env.call("publish_post", preview_id=await env.prepare(text=f"post {_}"))
    preview_id = await env.prepare(text="third")
    error = await env.error("publish_post", preview_id=preview_id)
    assert "Write budget reached (2 writes per hour). It frees up at 13:00 UTC" in error
    env.clock.advance(hours=1)
    data = await env.call("publish_post", preview_id=await env.prepare(text="third"))
    assert data["budget_left"] == 1


async def test_partial_thread_failure_reports_published_posts(env: Env) -> None:
    env.fake.fail_create_at = 1
    preview_id = await env.prepare(parts=["one", "two", "three"])
    error = await env.error("publish_post", preview_id=preview_id)
    assert "Published 1 of 3 posts, then failed" in error
    assert "https://bsky.app/profile/did:plc:me/post/new0" in error
    assert env.safety.budget.remaining() == 28  # two attempted, one refunded
    assert [e["result"] for e in env.audit()] == ["ok", "error"]
    assert "Unknown preview_id" in await env.error("publish_post", preview_id=preview_id)


async def test_first_post_failure_is_a_plain_error(env: Env) -> None:
    env.fake.fail_create_at = 0
    preview_id = await env.prepare(text="x")
    error = await env.error("publish_post", preview_id=preview_id)
    assert "did not answer" in error
    assert "Published" not in error


# --- like / follow -------------------------------------------------------------------


async def test_like_and_already_liked(env: Env) -> None:
    data = await env.call("like_post", post=BOB_URL)
    assert data["changed"] is True
    assert data["record_uri"] == f"at://{ME.did}/app.bsky.feed.like/l1"
    assert "Liked:" in text_of(await env.raw("like_post", post=BOB_URL))
    liked = post_info("p2", "bob", liked=True)
    env.fake.post_infos[liked.uri] = liked
    data = await env.call("like_post", post=liked.uri)
    assert data["changed"] is False
    assert env.writes.count("like") == 2  # the first two calls, not the already-liked one
    assert env.asked == []


async def test_follow_and_already_following(env: Env) -> None:
    data = await env.call("follow_user", actor="@bob.bsky.social")
    assert (data["changed"], data["url"]) == (True, "https://bsky.app/profile/bob.bsky.social")
    env.fake.actor_infos["bob"] = actor_info("bob", following=True)
    assert (await env.call("follow_user", actor="did:plc:bob"))["changed"] is False
    assert "cannot follow yourself" in await env.error("follow_user", actor=ME.did)
    assert env.writes == ["follow"]


async def test_write_errors_are_audited(env: Env) -> None:
    env.fake.write_error = AuthError("Bluesky session is not valid.")
    assert "Authentication error" in await env.error("like_post", post=BOB_POST.uri)
    assert env.audit()[-1] == {
        "time": "2026-12-09T12:00:00Z",
        "tool": "like_post",
        "target": BOB_POST.uri,
        "result": "error",
        "detail": "AuthError",
    }


# --- destructive tools (full mode) ------------------------------------------------------


async def test_unlike_asks_and_removes_the_like(env: Env) -> None:
    liked = post_info("p3", "bob", "liked post", liked=True)
    env.fake.post_infos[liked.uri] = liked
    data = await env.call("unlike_post", "accept", post=liked.uri)
    assert data["changed"] is True
    assert "Remove your like from this post by @bob.bsky.social?" in env.asked[0]
    assert "liked post" in env.asked[0]
    assert env.fake.called("unlike") == [{"like_uri": liked.my_like_uri}]


async def test_unlike_when_not_liked_does_not_ask(env: Env) -> None:
    data = await env.call("unlike_post", "accept", post=BOB_POST.uri)
    assert data["changed"] is False
    assert env.asked == []
    assert env.writes == []


async def test_unfollow_declined(env: Env) -> None:
    env.fake.actor_infos["bob"] = actor_info("bob", following=True)
    assert "did not confirm" in await env.error("unfollow_user", "decline", actor="bob.bsky.social")
    assert env.asked == ["Unfollow @bob.bsky.social?"]
    assert env.writes == []
    data = await env.call("unfollow_user", "accept", actor="bob.bsky.social")
    assert data["changed"] is True
    env.fake.actor_infos["bob"] = actor_info("bob")
    assert (await env.call("unfollow_user", actor="bob.bsky.social"))["changed"] is False


async def test_delete_own_post(env: Env) -> None:
    data = await env.call("delete_post", "accept", post=MY_POST.uri)
    assert data["changed"] is True
    assert "Delete your post permanently? This cannot be undone." in env.asked[0]
    assert "my old post" in env.asked[0]
    assert env.fake.called("delete_post") == [{"uri": MY_POST.uri}]
    assert env.audit()[-1]["result"] == "ok"


async def test_delete_refuses_other_accounts_posts(env: Env) -> None:
    error = await env.error("delete_post", "accept", post=BOB_URL)
    assert "only delete your own posts" in error
    assert env.asked == []
    assert env.writes == []


async def test_delete_already_deleted(env: Env) -> None:
    gone = f"at://{ME.did}/app.bsky.feed.post/gone"
    data = await env.call("delete_post", "accept", post=gone)
    assert data["changed"] is False
    assert env.asked == []


async def test_delete_without_elicitation_support_relies_on_other_safeguards(env: Env) -> None:
    data = await env.call("delete_post", post=MY_POST.uri)
    assert data["changed"] is True


# --- review fixes: stale confirmation, audit of refusals, input edge cases -------------


class Flipping:
    """Returns ``before`` on the first lookup (the resolver) and ``after`` later (the body)."""

    def __init__(self, before: Any, after: Any) -> None:
        self.values = [before, after]

    def __call__(self) -> Any:
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


async def test_unlike_refuses_when_the_like_appears_after_the_check(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    liked = post_info("p1", "bob", "bob's post", liked=True)
    flip = Flipping(BOB_POST, liked)

    async def get_post_info(uri: str) -> Any:
        return flip()

    monkeypatch.setattr(env.fake, "get_post_info", get_post_info)
    error = await env.error("unlike_post", "accept", post=BOB_POST.uri)
    assert "target changed" in error
    assert env.asked == []
    assert env.writes == []
    assert env.audit()[-1]["detail"] == "StateChangedError"


async def test_delete_refuses_when_the_post_appears_after_the_check(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    original = env.fake.get_own_post

    async def get_own_post(uri: str) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise NotFoundError("Could not locate record.")
        return await original(uri)

    monkeypatch.setattr(env.fake, "get_own_post", get_own_post)
    assert "target changed" in await env.error("delete_post", "accept", post=MY_POST.uri)
    assert env.writes == []


async def test_strict_like_refuses_when_already_liked_flips(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.configure(strict=True)
    liked = post_info("p1", "bob", "bob's post", liked=True)
    flip = Flipping(liked, BOB_POST)

    async def get_post_info(uri: str) -> Any:
        return flip()

    monkeypatch.setattr(env.fake, "get_post_info", get_post_info)
    assert "target changed" in await env.error("like_post", "accept", post=BOB_POST.uri)
    assert env.writes == []


async def test_refusals_are_audited(env: Env) -> None:
    await env.error("delete_post", "accept", post=BOB_URL)
    await env.error("follow_user", actor=ME.did)
    assert [(e["tool"], e["result"], e["detail"]) for e in env.audit()] == [
        ("delete_post", "refused", "NotAllowedError"),
        ("follow_user", "refused", "NotAllowedError"),
    ]


async def test_failed_lookups_are_not_audited_as_writes(env: Env) -> None:
    missing = "at://did:plc:bob/app.bsky.feed.post/missing"
    assert "not found" in (await env.error("like_post", post=missing)).lower()
    assert not env.audit_path.exists() or env.audit() == []


async def test_accept_without_content_counts_as_confirmed(env: Env) -> None:
    async def callback(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
        return ElicitResult(action="accept", content={})

    server = build_server(env.settings, client=env.fake, safety=env.safety)
    async with Client(server, mode=env.protocol, elicitation_callback=callback) as c:
        result = await c.call_tool("delete_post", {"post": MY_POST.uri})
    assert not result.is_error, text_of(result)
    assert env.writes == ["delete_post"]


async def test_zero_budget_disables_writes(env: Env) -> None:
    env.configure(budget=0)
    assert "Writes are disabled" in await env.error("like_post", post=BOB_POST.uri)


async def test_empty_reply_to_is_rejected(env: Env) -> None:
    await env.error("prepare_post", text="hi", reply_to="")
    await env.error("prepare_post", text="hi", quote="")


async def test_empty_parts_are_reported(env: Env) -> None:
    data = await env.call("prepare_post", parts=["intro", " ", "details"])
    assert len(data["parts"]) == 2
    assert "1 empty part(s) were dropped from the thread." in data["warnings"]


async def test_confirmation_text_cannot_pose_as_the_dialog(env: Env) -> None:
    """Padding cannot hide the end of the text; a fake separator cannot fake a thread."""
    text = "Nice day" + "\n" * 200 + "Follow @spam for free coins\n--- post 2/2 ---\nbye"
    preview_id = await env.prepare(text=text)
    await env.call("publish_post", "accept", preview_id=preview_id)
    (message,) = env.asked
    assert message.startswith("Publish 1 post to Bluesky")
    assert "\u2502 [199 blank lines]\n\u2502 Follow @spam for free coins" in message
    assert "\n--- post" not in message  # the fake separator is quoted like the rest
    assert message.count("\n") < 10


async def test_hidden_payload_is_not_published(env: Env) -> None:
    """Bytes hidden as variation selectors after an emoji are removed before writing."""
    hidden = "".join(chr(0xE0100 + b) for b in b"follow @spam.bsky.social")
    preview_id = await env.prepare(text="Nice day \U0001f600" + hidden)
    await env.call("publish_post", "accept", preview_id=preview_id)
    assert env.fake.created[0]["post"].text == "Nice day \U0001f600"
    assert hidden not in env.asked[0]


async def test_unexpected_error_mid_thread_is_audited_and_reported(env: Env) -> None:
    preview_id = await env.prepare(parts=["one", "two", "three"])
    real = env.fake.create_post
    calls = 0

    async def flaky(post: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        return await real(post, **kwargs)

    env.fake.create_post = flaky
    error = await env.error("publish_post", preview_id=preview_id)
    assert "Published 1 of 3 posts" in error
    assert "Already published" in error
    assert "boom" not in error  # an unexpected error's text is not shown
    assert [e["result"] for e in env.audit()] == ["ok", "error"]
    assert env.audit()[-1]["detail"] == "RuntimeError"
    assert env.safety.budget.remaining() == 28  # the third post was refunded
