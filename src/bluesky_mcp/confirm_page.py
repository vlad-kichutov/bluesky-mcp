"""A local web page where the user confirms a write, for clients that cannot ask.

Without MCP elicitation the server has no way to put a question to the user, and
anything it returns goes to the model. This page is the way around that: the
server serves the question on 127.0.0.1 at a one-time address, and the user
answers in their own browser. The address never reaches the model:

* with ``BLUESKY_CONFIRM_PAGE=1`` (stdio only) the server opens it in the
  browser itself and waits for the answer;
* a client that supports URL elicitation gets it in a ``-32042`` error, which
  the client shows to the user, not to the model; the model calls the tool
  again once the user has answered.

It is a speed bump, not a wall: another program running as the same user could
read the address (from the process list of the browser, for example) and press
the button. The checks below stop web pages and other machines, not local code.

* The server listens on 127.0.0.1 only, on a random port, from a separate thread.
* Each question gets its own random 256-bit address, valid for a few minutes
  and for one answer. Anything else gets 404.
* An answer must be a POST whose ``Origin`` and ``Host`` are this page's own,
  so another site cannot submit the form, and a rebound DNS name cannot reach it.
* The page loads nothing, runs no script and cannot be framed; the question is
  HTML-escaped, so a post's text cannot change the page.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import secrets
import socket
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qs

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

logger = logging.getLogger(__name__)

PAGE_TTL = 300.0
"""Seconds an address stays valid, and an answer stays usable by a later call."""
WAIT_TIMEOUT = 120.0
"""Seconds a tool call waits for the user when the server opened the page itself."""
MAX_FORM_BYTES = 1024

Decision = Literal["confirmed", "declined"]

_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    # Not no-referrer: with it, browsers send "Origin: null" on the form's POST,
    # and the Origin check would refuse the user's own answer.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}

_STYLE = """
body { font: 16px/1.5 system-ui, sans-serif; max-width: 42rem; margin: 3rem auto;
       padding: 0 1rem; color: #1a1a1a; background: #fafafa; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; background: #fff;
      border: 1px solid #ccc; border-radius: 6px; padding: 1rem; }
button { font: inherit; padding: .5rem 1.25rem; margin-right: .75rem;
         border-radius: 6px; border: 1px solid #888; cursor: pointer; }
button[value=confirm] { background: #0a7a3b; color: #fff; border-color: #0a7a3b; }
small { color: #555; }
"""


def binding(question: str) -> str:
    """The key an answer is kept under: the exact question the user saw."""
    return hashlib.sha256(question.encode()).hexdigest()


@dataclass
class _Request:
    question: str
    key: str
    expires: float
    decision: Decision | None = None
    waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[Decision]]] = field(
        default_factory=lambda: []
    )


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )
    return HTMLResponse(document, status_code=status, headers=_HEADERS)


_GONE = (
    "<h1>This link is no longer valid</h1><p>It was used already or has expired. "
    "Nothing was written. Ask the assistant again if you still want to do this.</p>"
)


class ConfirmPage:
    """One-time confirmation pages, served on demand from a background thread."""

    def __init__(
        self,
        *,
        ttl: float = PAGE_TTL,
        clock: Callable[[], float] = time.monotonic,
        opener: Callable[[str], object] | None = None,
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._opener = opener or _open_browser
        self._lock = threading.Lock()
        self._by_token: dict[str, _Request] = {}
        self._by_key: dict[str, str] = {}  # binding -> token
        self._origin: str | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    # -- the tool side ---------------------------------------------------------

    def url_for(self, question: str) -> str:
        """The page for ``question``: the pending one if there is one, else a new one."""
        origin = self._start()
        with self._lock:
            self._expire()
            token = self._by_key.get(binding(question))
            if token is None or self._by_token[token].decision is not None:
                token = secrets.token_urlsafe(32)
                key = binding(question)
                self._by_token[token] = _Request(question, key, self._clock() + self._ttl)
                self._by_key[key] = token
        return f"{origin}/confirm/{token}"

    def take(self, question: str) -> Decision | None:
        """The user's answer to ``question``, once: a second call returns None."""
        with self._lock:
            self._expire()
            token = self._by_key.get(binding(question))
            if token is None or self._by_token[token].decision is None:
                return None
            decision = self._by_token[token].decision
            self._forget(token)
            return decision

    async def ask(self, question: str, *, wait: float = WAIT_TIMEOUT) -> Decision | None:
        """Open the page in the user's browser and wait for the answer.

        Returns None if the user did not answer in time or the browser could not be
        opened; the page then stops accepting answers.
        """
        url = self.url_for(question)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Decision] = loop.create_future()
        with self._lock:
            token = self._by_key[binding(question)]
            self._by_token[token].waiters.append((loop, future))
        try:
            opened = await asyncio.to_thread(self._opener, url)
            if opened is False:
                logger.warning("could not open the confirmation page in a browser")
                return None
            async with asyncio.timeout(wait):
                return await future
        except TimeoutError:
            return None
        finally:
            with self._lock:
                if token in self._by_token:
                    self._forget(token)

    def close(self) -> None:
        if self._server is not None and self._thread is not None:
            self._server.should_exit = True
            self._thread.join(timeout=5)
        self._server = self._thread = None

    # -- internals -------------------------------------------------------------

    def _forget(self, token: str) -> None:
        request = self._by_token.pop(token)
        if self._by_key.get(request.key) == token:
            del self._by_key[request.key]

    def _expire(self) -> None:
        now = self._clock()
        for token in [t for t, r in self._by_token.items() if r.expires <= now]:
            self._forget(token)

    def _start(self) -> str:
        """Start the page server once; return its origin."""
        with self._lock:
            if self._origin is not None:
                return self._origin
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            app = Starlette(
                routes=[Route("/confirm/{token}", self._handle, methods=["GET", "POST"])]
            )
            config = uvicorn.Config(
                app,
                log_config=None,
                access_log=False,  # request lines would carry the one-time tokens
                lifespan="off",
                server_header=False,
            )
            server = uvicorn.Server(config)
            # A thread of its own: uvicorn in the main thread would take over Ctrl+C.
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, name="confirm-page", daemon=True
            )
            thread.start()
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                raise OSError("the confirmation page could not start")
            self._server, self._thread = server, thread
            self._origin = f"http://127.0.0.1:{port}"
            return self._origin

    async def _handle(self, request: Request) -> Response:
        origin = self._origin or ""
        if request.headers.get("host") != origin.removeprefix("http://"):
            return Response("Invalid Host header", status_code=421, headers=_HEADERS)
        token = request.path_params["token"]
        with self._lock:
            self._expire()
            pending = self._by_token.get(token)
            question = pending.question if pending and pending.decision is None else None
        if question is None:
            return _page("Link expired", _GONE, status=404)
        if request.method == "GET":
            return self._question_page(question)
        if request.headers.get("origin") != origin:
            return Response("Invalid Origin header", status_code=403, headers=_HEADERS)
        return await self._answer(token, request)

    async def _answer(self, token: str, request: Request) -> Response:
        body = await request.body()
        if len(body) > MAX_FORM_BYTES:
            return Response("Form too large", status_code=413, headers=_HEADERS)
        choice = parse_qs(body.decode("ascii", "replace")).get("decision", [""])[0]
        if choice not in ("confirm", "decline"):
            return Response("Unknown answer", status_code=400, headers=_HEADERS)
        decision: Decision = "confirmed" if choice == "confirm" else "declined"
        with self._lock:
            pending = self._by_token.get(token)
            if pending is None or pending.decision is not None:
                return _page("Link expired", _GONE, status=404)
            pending.decision = decision
            waiters, pending.waiters = pending.waiters, []
        for loop, future in waiters:
            loop.call_soon_threadsafe(_settle, future, decision)
        if decision == "confirmed":
            text = "<h1>Confirmed</h1><p>You can close this tab and go back to the assistant.</p>"
        else:
            text = "<h1>Declined</h1><p>Nothing will be written. You can close this tab.</p>"
        return _page(decision.title(), text)

    @staticmethod
    def _question_page(question: str) -> HTMLResponse:
        body = (
            "<h1>Confirm in bluesky-mcp</h1>"
            "<p>Your AI assistant asks to do this on your Bluesky account:</p>"
            f"<pre>{html.escape(question)}</pre>"
            '<form method="post">'
            '<button type="submit" name="decision" value="confirm">Confirm</button>'
            '<button type="submit" name="decision" value="decline">Decline</button>'
            "</form>"
            "<p><small>The assistant cannot see or press these buttons. "
            "This link works once and expires in a few minutes.</small></p>"
        )
        return _page("Confirm: bluesky-mcp", body)


def _open_browser(url: str) -> bool:
    return webbrowser.open(url)


def _settle(future: asyncio.Future[Decision], decision: Decision) -> None:
    if not future.done():
        future.set_result(decision)
