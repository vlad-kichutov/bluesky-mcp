"""Streamable HTTP transport, for clients that cannot start a local process.

Three checks guard it, all on the server:

* It listens on 127.0.0.1 unless ``BLUESKY_HTTP_HOST`` says otherwise, and on
  any other address it refuses to start without a bearer token and a list of
  allowed host names (see ``Settings._check_http``).
* With a token, every request must carry ``Authorization: Bearer <token>``. The
  comparison takes constant time; a wrong token gets 401 and nothing else.
* The ``Host`` and ``Origin`` headers are checked by the SDK against an
  allow-list, so a web page cannot reach a local server by DNS rebinding.
  Clients that are not browsers send no ``Origin`` and are not affected.
"""

from __future__ import annotations

import hmac
import json

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from bluesky_mcp.config import Settings

MCP_PATH = "/mcp"


class BearerTokenMiddleware:
    """Reject every HTTP request that does not carry the bearer token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self._authorized(Headers(scope=scope)):
            body = json.dumps({"error": "unauthorized"}).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                        (b"www-authenticate", b'Bearer realm="bluesky-mcp"'),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)

    def _authorized(self, headers: Headers) -> bool:
        scheme, _, value = headers.get("authorization", "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            value.strip().encode(), self._token
        )


def security_settings(settings: Settings) -> TransportSecuritySettings:
    """Host and Origin allow-lists: localhost by default, plus what the user lists."""
    hosts = list(settings.http_allowed_hosts)
    origins = list(settings.http_allowed_origins)
    if settings.http_loopback:
        hosts += ["127.0.0.1:*", "localhost:*", "[::1]:*"]
        origins += ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


def http_app(server: MCPServer, settings: Settings) -> ASGIApp:
    """The ASGI app serving ``server`` at ``/mcp`` with the checks above."""
    app: ASGIApp = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        transport_security=security_settings(settings),
        host=settings.http_host,
    )
    if settings.http_token is not None:
        app = BearerTokenMiddleware(app, settings.http_token.get_secret_value())
    return app


def serve_http(server: MCPServer, settings: Settings) -> None:
    """Run the HTTP server until interrupted. Logs go through our stderr handler."""
    config = uvicorn.Config(
        http_app(server, settings),
        host=settings.http_host,
        port=settings.http_port,
        log_config=None,  # keep our JSON logging; uvicorn would add its own handlers
        access_log=False,  # request lines would carry client addresses and paths
        server_header=False,
    )
    uvicorn.Server(config).run()
