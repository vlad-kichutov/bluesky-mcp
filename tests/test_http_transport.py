"""Streamable HTTP: bearer token, Host and Origin checks, on a real local socket."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from bluesky_mcp.config import ConfigError, Settings, load_settings
from bluesky_mcp.http_transport import MCP_PATH, http_app, security_settings
from bluesky_mcp.server import build_server
from tests.conftest import FAKE_ENV
from tests.fakes import FakeBluesky

TOKEN = "t" * 40
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"accept": "application/json, text/event-stream"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@pytest.fixture
def serve() -> Iterator[Any]:
    """Start the HTTP app for some settings on 127.0.0.1; return its base URL."""
    servers: list[tuple[uvicorn.Server, threading.Thread]] = []

    def start(settings: Settings) -> str:
        port = free_port()
        app = http_app(build_server(settings, client=FakeBluesky()), settings)
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, lifespan="on")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.02)
        servers.append((server, thread))
        return f"http://127.0.0.1:{port}"

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(timeout=10)


def http_settings(**env: str) -> Settings:
    return load_settings({**FAKE_ENV, "BLUESKY_TRANSPORT": "http", **env})


def post(url: str, headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.post(url + MCP_PATH, json=INIT, headers={**MCP_HEADERS, **(headers or {})})


async def test_local_server_answers_mcp(serve: Any) -> None:
    base = serve(http_settings())
    async with Client(base + MCP_PATH) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
    assert "get_thread" in tools


async def test_token_is_required_when_set(serve: Any) -> None:
    base = serve(http_settings(BLUESKY_HTTP_TOKEN=TOKEN))
    assert post(base).status_code == 401
    assert post(base, {"authorization": "Bearer wrong"}).status_code == 401
    assert post(base, {"authorization": f"Basic {TOKEN}"}).status_code == 401
    denied = post(base, {"authorization": f"Bearer {TOKEN}x"})
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"].startswith("Bearer")
    assert TOKEN not in denied.text
    assert post(base, {"authorization": f"Bearer {TOKEN}"}).status_code == 200

    http = httpx2.AsyncClient(headers={"authorization": f"Bearer {TOKEN}"})
    async with http, Client(streamable_http_client(base + MCP_PATH, http_client=http)) as c:
        assert (await c.list_tools()).tools


def test_dns_rebinding_is_blocked(serve: Any) -> None:
    base = serve(http_settings())
    assert post(base, {"host": "evil.example:80"}).status_code == 421
    assert post(base, {"origin": "https://evil.example"}).status_code == 403
    assert post(base, {"origin": "http://localhost:3000"}).status_code == 200


def test_allowed_hosts_and_origins_extend_localhost() -> None:
    sec = security_settings(
        http_settings(
            BLUESKY_HTTP_ALLOWED_HOSTS="mcp.example.com:443, ",
            BLUESKY_HTTP_ALLOWED_ORIGINS="https://app.example.com",
        )
    )
    assert sec.allowed_hosts[0] == "mcp.example.com:443"
    assert "localhost:*" in sec.allowed_hosts
    assert sec.allowed_origins[0] == "https://app.example.com"


def test_remote_listen_needs_token_and_hosts() -> None:
    with pytest.raises(ConfigError, match=r"BLUESKY_HTTP_TOKEN: listening on 0\.0\.0\.0"):
        http_settings(BLUESKY_HTTP_HOST="0.0.0.0")  # noqa: S104 - the case under test
    with pytest.raises(ConfigError, match="BLUESKY_HTTP_ALLOWED_HOSTS"):
        http_settings(BLUESKY_HTTP_HOST="0.0.0.0", BLUESKY_HTTP_TOKEN=TOKEN)  # noqa: S104
    remote = http_settings(
        BLUESKY_HTTP_HOST="0.0.0.0",  # noqa: S104
        BLUESKY_HTTP_TOKEN=TOKEN,
        BLUESKY_HTTP_ALLOWED_HOSTS="mcp.example.com:443",
    )
    sec = security_settings(remote)
    assert sec.allowed_hosts == ["mcp.example.com:443"]  # no localhost entries
    # stdio ignores the HTTP settings
    assert load_settings({**FAKE_ENV, "BLUESKY_HTTP_HOST": "0.0.0.0"}).transport == "stdio"  # noqa: S104


def test_short_token_and_bad_transport_are_refused() -> None:
    with pytest.raises(ConfigError, match="BLUESKY_HTTP_TOKEN: must be at least 32"):
        http_settings(BLUESKY_HTTP_TOKEN="short")  # noqa: S106 - a test value
    with pytest.raises(ConfigError, match="BLUESKY_TRANSPORT"):
        http_settings(BLUESKY_TRANSPORT="sse")
    assert http_settings(BLUESKY_TRANSPORT=" HTTP ").transport == "http"
