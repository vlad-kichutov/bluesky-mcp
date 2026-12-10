"""The local confirmation page, for clients that cannot ask the user."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from mcp import Client
from mcp.server.mcpserver import AcceptedElicitation, Context
from mcp.shared.exceptions import UrlElicitationRequiredError
from mcp.types import ClientCapabilities, ElicitationCapability, UrlElicitationCapability

from bluesky_mcp.config import ConfigError, Mode, Settings, load_settings
from bluesky_mcp.confirm_page import ConfirmPage
from bluesky_mcp.resources import guide
from bluesky_mcp.safety import AuditLog, DeclinedError, PreviewStore, WriteBudget, WriteSafety
from bluesky_mcp.server import build_safety, build_server
from bluesky_mcp.tools.writekit import Answer, NotAsked, WriteKit
from tests.conftest import FAKE_ENV
from tests.fakes import FakeBluesky

QUESTION = 'Publish this post?\n| <script>alert("x")</script> & more'


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def page() -> Any:
    pages: list[ConfirmPage] = []

    def make(**kwargs: Any) -> ConfirmPage:
        p = ConfirmPage(**kwargs)
        pages.append(p)
        return p

    yield make
    for p in pages:
        p.close()


def origin_of(url: str) -> str:
    return url.split("/confirm/", maxsplit=1)[0]


def answer(url: str, choice: str = "confirm", **headers: str) -> httpx2.Response:
    return httpx2.post(
        url,
        content=f"decision={choice}",
        headers={
            "content-type": "application/x-www-form-urlencoded",
            "origin": origin_of(url),
            **headers,
        },
    )


def test_page_shows_the_question_escaped(page: Any) -> None:
    url = page().url_for(QUESTION)
    assert url.startswith("http://127.0.0.1:")
    shown = httpx2.get(url)
    assert shown.status_code == 200
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more" in shown.text
    assert "<script>" not in shown.text
    assert "default-src 'none'" in shown.headers["content-security-policy"]
    assert shown.headers["x-frame-options"] == "DENY"
    assert shown.headers["cache-control"] == "no-store"
    # no-referrer would make browsers send "Origin: null", refusing real answers
    assert shown.headers["referrer-policy"] == "same-origin"


def test_answer_is_one_time_and_taken_once(page: Any) -> None:
    p = page()
    url = p.url_for(QUESTION)
    assert p.url_for(QUESTION) == url  # still pending: the same page
    assert p.take(QUESTION) is None
    assert answer(url).status_code == 200
    assert answer(url).status_code == 404  # used
    assert httpx2.get(url).status_code == 404
    assert p.take(QUESTION) == "confirmed"
    assert p.take(QUESTION) is None  # taken once
    assert p.url_for(QUESTION) != url  # a fresh page for a new attempt


def test_decline(page: Any) -> None:
    p = page()
    url = p.url_for(QUESTION)
    assert "Nothing will be written" in answer(url, "decline").text
    assert p.take(QUESTION) == "declined"


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"origin": "https://evil.example"}, 403),
        ({"origin": ""}, 403),
        ({"host": "evil.example"}, 421),
    ],
)
def test_foreign_requests_are_refused(page: Any, headers: dict[str, str], status: int) -> None:
    p = page()
    url = p.url_for(QUESTION)
    assert answer(url, **headers).status_code == status
    assert p.take(QUESTION) is None
    assert answer(url).status_code == 200  # the page still works for the user


def test_bad_forms_and_unknown_links(page: Any) -> None:
    p = page()
    url = p.url_for(QUESTION)
    assert answer(url, "maybe").status_code == 400
    big = httpx2.post(
        url, content="decision=confirm&x=" + "a" * 2000, headers={"origin": origin_of(url)}
    )
    assert big.status_code == 413
    assert httpx2.get(origin_of(url) + "/confirm/nope").status_code == 404
    assert httpx2.get(origin_of(url) + "/").status_code == 404


def test_links_expire(page: Any) -> None:
    clock = Clock()
    p = page(clock=clock, ttl=60)
    url = p.url_for(QUESTION)
    clock.now += 61
    assert httpx2.get(url).status_code == 404
    url = p.url_for(QUESTION)
    assert answer(url).status_code == 200
    clock.now += 61
    assert p.take(QUESTION) is None  # an old answer is not used


def no_browser(url: str) -> bool:
    return False  # what webbrowser.open says when no browser can be found


def browser(choice: str | None) -> Any:
    """A fake browser: answers the page from another thread, or never."""

    def open_url(url: str) -> bool:
        if choice is not None:
            threading.Thread(target=answer, args=(url, choice), daemon=True).start()
        return True

    return open_url


async def test_ask_waits_for_the_browser(page: Any) -> None:
    assert await page(opener=browser("confirm")).ask(QUESTION) == "confirmed"
    assert await page(opener=browser("decline")).ask(QUESTION) == "declined"
    p = page(opener=browser(None))
    assert await p.ask(QUESTION, wait=0.2) is None
    assert p.take(QUESTION) is None  # the page is gone after the wait
    assert await page(opener=no_browser).ask(QUESTION) is None


# --- through the write tools -------------------------------------------------------


def safety(page: ConfirmPage, *, open_page: bool) -> WriteSafety:
    return WriteSafety(
        previews=PreviewStore(),
        budget=WriteBudget(30),
        audit=AuditLog(None),
        page=page,
        open_page=open_page,
    )


async def publish(settings: Settings, writes: WriteSafety) -> Any:
    fake = FakeBluesky()
    srv = build_server(settings.model_copy(update={"mode": Mode.WRITE}), client=fake, safety=writes)
    async with Client(srv) as c:  # this client declares no elicitation
        prepared = await c.call_tool("prepare_post", {"text": "hello"})
        assert not prepared.is_error, prepared.content
        preview_id = cast(dict[str, Any], prepared.structured_content)["preview_id"]
        result = await c.call_tool("publish_post", {"preview_id": preview_id})
    return result, fake


async def test_browser_confirmation_publishes(settings: Settings, page: Any) -> None:
    result, fake = await publish(settings, safety(page(opener=browser("confirm")), open_page=True))
    assert not result.is_error, result.content
    assert fake.called("create_post")


async def test_browser_decline_writes_nothing(settings: Settings, page: Any) -> None:
    result, fake = await publish(settings, safety(page(opener=browser("decline")), open_page=True))
    assert result.is_error
    assert "did not confirm on the confirmation page" in str(result.content)
    assert not fake.called("create_post")


async def test_without_the_setting_no_page_opens(settings: Settings, page: Any) -> None:
    def never(url: str) -> bool:
        raise AssertionError("opened")

    result, fake = await publish(settings, safety(page(opener=never), open_page=False))
    assert not result.is_error  # as before: preview -> commit only
    assert fake.called("create_post")


def url_only_ctx() -> Context:
    caps = ClientCapabilities(elicitation=ElicitationCapability(url=UrlElicitationCapability()))
    return cast(Context, SimpleNamespace(client_capabilities=caps))


async def test_url_elicitation_client_confirms_in_the_page(page: Any) -> None:
    kit = WriteKit(FakeBluesky(), safety(page(), open_page=False))
    asked = kit.ask(url_only_ctx(), QUESTION, dangerous=True)
    assert isinstance(asked, NotAsked)
    assert asked.reason == "url"
    resolved = cast(Answer, AcceptedElicitation(data=asked))
    with pytest.raises(UrlElicitationRequiredError) as raised:
        await kit.check(resolved, dangerous=True)
    url = raised.value.elicitations[0].url
    with pytest.raises(UrlElicitationRequiredError) as again:  # the model calls too early
        await kit.check(resolved, dangerous=True)
    assert again.value.elicitations[0].url == url
    assert answer(url).status_code == 200
    await kit.check(resolved, dangerous=True)  # goes ahead
    with pytest.raises(UrlElicitationRequiredError):  # the answer is used up
        await kit.check(resolved, dangerous=True)
    answer(await _url_of(kit, resolved), "decline")
    with pytest.raises(DeclinedError):
        await kit.check(resolved, dangerous=True)


async def _url_of(kit: WriteKit, resolved: Answer) -> str:
    with pytest.raises(UrlElicitationRequiredError) as raised:
        await kit.check(resolved, dangerous=True)
    return raised.value.elicitations[0].url


async def test_safe_writes_skip_the_page(page: Any) -> None:
    kit = WriteKit(FakeBluesky(), safety(page(opener=browser(None)), open_page=True))
    asked = kit.ask(url_only_ctx(), "Like this post?", dangerous=False)
    assert isinstance(asked, NotAsked)
    assert asked.reason == "not_needed"
    await kit.check(cast(Answer, AcceptedElicitation(data=asked)), dangerous=False)


async def test_page_lets_strict_mode_work_without_elicitation(page: Any) -> None:
    strict = replace(
        safety(page(opener=browser("confirm")), open_page=True), require_confirmation=True
    )
    kit = WriteKit(FakeBluesky(), strict)
    asked = kit.ask(url_only_ctx(), "Mute @bob?", dangerous=False)
    assert isinstance(asked, NotAsked)
    assert asked.reason == "url"  # strict: even a safe write is asked
    unsupported = NotAsked(reason="unsupported", question="Send this message?")
    await kit.check(
        cast(Answer, AcceptedElicitation(data=unsupported)), dangerous=True, always=True
    )


def test_confirm_page_setting() -> None:
    assert load_settings({**FAKE_ENV, "BLUESKY_CONFIRM_PAGE": "1"}).confirm_page
    with pytest.raises(ConfigError, match="BLUESKY_CONFIRM_PAGE: works only with stdio"):
        load_settings({**FAKE_ENV, "BLUESKY_CONFIRM_PAGE": "1", "BLUESKY_TRANSPORT": "http"})


def test_remote_http_server_has_no_page(settings: Settings) -> None:
    remote = settings.model_copy(
        update={"mode": Mode.WRITE, "transport": "http", "http_host": "0.0.0.0"}  # noqa: S104
    )
    assert build_safety(remote).page is None
    assert build_safety(settings.model_copy(update={"mode": Mode.WRITE})).page is not None


async def test_tests_never_open_a_real_browser(page: Any) -> None:
    with pytest.raises(AssertionError, match="tried to open a browser"):
        await page().ask(QUESTION, wait=1)


@pytest.mark.parametrize(
    ("strict", "expected"),
    [
        (False, "Before publishing, deleting, blocking and sending messages. Clients"),
        (True, "Before every write. Clients that cannot ask get a confirmation page"),
    ],
)
def test_guide_mentions_the_page(settings: Settings, strict: bool, expected: str) -> None:
    on = settings.model_copy(
        update={"mode": Mode.WRITE, "confirm_page": True, "require_confirmation": strict}
    )
    assert expected in guide(on)


def test_waiting_for_the_page_is_audited(page: Any, tmp_path: Path) -> None:
    log = tmp_path / "audit.jsonl"
    writes = replace(safety(page(), open_page=False), audit=AuditLog(log))
    kit = WriteKit(FakeBluesky(), writes)
    with pytest.raises(UrlElicitationRequiredError), kit.audited("delete_post", "at://x"):
        raise UrlElicitationRequiredError([])
    entry = json.loads(log.read_text())
    assert (entry["result"], entry["detail"]) == ("refused", "awaiting confirmation page")
