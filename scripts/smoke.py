"""Smoke-test an installed bluesky-mcp: start it over stdio and list its tools.

Standard library only, so it runs against a bare wheel install or a Docker image:

    python scripts/smoke.py -- .venv-smoke/bin/bluesky-mcp
    python scripts/smoke.py -- docker run -i --rm -e BLUESKY_HANDLE -e BLUESKY_APP_PASSWORD IMAGE

The server gets placeholder credentials; it never logs in, because listing tools
needs no network. Checks: the handshake works, the read-only tool set is there,
and stdout carries nothing but JSON-RPC.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from typing import IO, Any

EXPECTED_TOOLS = {
    "get_notifications",
    "find_unanswered_mentions",
    "get_timeline",
    "search_posts",
    "get_thread",
    "get_profile",
    "catch_up",
}
PLACEHOLDER_ENV = {
    "BLUESKY_HANDLE": "smoke.bsky.social",
    "BLUESKY_APP_PASSWORD": "abcd-efgh-ijkl-mnop",
}
TIMEOUT = 60


def _message(id_: int | None, method: str, params: dict[str, Any] | None = None) -> str:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if id_ is not None:
        msg["id"] = id_
    if params is not None:
        msg["params"] = params
    return json.dumps(msg) + "\n"


class SmokeError(Exception):
    """A smoke check failed."""


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise SmokeError(message)


def _read_message(stream: IO[str]) -> dict[str, Any]:
    line = stream.readline()
    if not line:
        raise SmokeError("the server closed stdout without answering")
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        raise SmokeError(f"stdout is not JSON-RPC: {line!r}") from None


def _talk(proc: subprocess.Popen[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Handshake and list tools; return the two responses."""
    if proc.stdin is None or proc.stdout is None:  # pragma: no cover - PIPE was given
        raise SmokeError("no pipes to the server")
    initialize = {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "smoke", "version": "0"},
    }
    proc.stdin.write(_message(1, "initialize", initialize))
    proc.stdin.flush()
    init = _read_message(proc.stdout)
    proc.stdin.write(_message(None, "notifications/initialized") + _message(2, "tools/list"))
    proc.stdin.flush()
    return init, _read_message(proc.stdout)


def smoke(command: list[str], timeout: float = TIMEOUT) -> str:
    """Run the checks; return the server version, or raise SmokeError."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("BLUESKY_")}
    env.update(PLACEHOLDER_ENV)
    proc = subprocess.Popen(  # noqa: S603 - the command is the caller's own
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    # A silent or stuck server must fail the check, not hang it: kill it on timeout.
    watchdog = threading.Timer(timeout, proc.kill)
    watchdog.start()
    try:
        init, listed = _talk(proc)
        rest, stderr = proc.communicate()  # closing stdin stops the server
    except SmokeError as exc:
        proc.kill()
        _, stderr = proc.communicate()
        killed = watchdog.finished.is_set()
        reason = f"no answer within {timeout} s" if killed else f"exit code {proc.returncode}"
        raise SmokeError(f"{exc} ({reason})\n{stderr}") from None
    finally:
        watchdog.cancel()
    _check(proc.returncode == 0, f"exit code {proc.returncode}\n{stderr}")
    _check(rest.strip() == "", f"unexpected stdout after the responses: {rest!r}")
    _check(init.get("id") == 1 and "result" in init, f"bad initialize response: {init}")
    info = init["result"]["serverInfo"]
    _check(info["name"] == "bluesky-mcp", f"server name: {info}")
    _check(listed.get("id") == 2 and "result" in listed, f"bad tools/list response: {listed}")
    tools = {t["name"] for t in listed["result"]["tools"]}
    _check(tools == EXPECTED_TOOLS, f"read-only tools: {sorted(tools)}")
    return str(info["version"])


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        sys.exit("usage: smoke.py -- <command that starts bluesky-mcp>")
    try:
        version = smoke(args)
    except SmokeError as exc:
        sys.exit(f"smoke test FAILED: {exc}")
    print(f"smoke test passed: bluesky-mcp {version}")


if __name__ == "__main__":
    main()
