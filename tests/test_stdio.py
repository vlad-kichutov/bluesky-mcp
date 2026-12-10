"""Run the real ``bluesky-mcp`` entry point as a subprocess.

In stdio mode stdout is the protocol channel: every line must be a JSON-RPC
message, and logs must go to stderr.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client, StdioServerParameters

from tests.conftest import FAKE_ENV, FAKE_PASSWORD

TIMEOUT = 30


def _env(**overrides: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BLUESKY_")}
    env.update(FAKE_ENV)
    env["BLUESKY_DATA_DIR"] = "off"  # a subprocess must not touch the user's real state
    env["BLUESKY_LOG_LEVEL"] = "DEBUG"
    env.update(overrides)
    return env


def _cmd() -> list[str]:
    return [sys.executable, "-m", "bluesky_mcp"]


def _request(id_: int, method: str, params: dict[str, Any] | None = None) -> str:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg)


def test_stdout_carries_only_json_rpc() -> None:
    proc = subprocess.Popen(
        _cmd(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(),
        text=True,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    init = _request(
        1,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "stdout-test", "version": "0"},
        },
    )
    proc.stdin.write(init + "\n")
    proc.stdin.flush()
    responses = [json.loads(proc.stdout.readline())]
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.write(_request(2, "tools/list") + "\n")
    proc.stdin.flush()
    responses.append(json.loads(proc.stdout.readline()))
    stdout_rest, stderr = proc.communicate(timeout=TIMEOUT)  # closes stdin -> server exits

    assert proc.returncode == 0, stderr
    assert stdout_rest == "", f"unexpected stdout: {stdout_rest!r}"
    for msg in responses:
        assert msg["jsonrpc"] == "2.0"
        assert "error" not in msg
    assert responses[0]["result"]["serverInfo"]["name"] == "bluesky-mcp"
    assert len(responses[1]["result"]["tools"]) == 7

    # Logs went to stderr as JSON, and never contain the password.
    log_lines = [json.loads(line) for line in stderr.splitlines() if line.strip()]
    assert any(r["msg"] == "starting" for r in log_lines)
    assert FAKE_PASSWORD not in stderr


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"BLUESKY_HANDLE": ""}, "BLUESKY_HANDLE"),
        ({"BLUESKY_APP_PASSWORD": "my-real-password"}, "BLUESKY_APP_PASSWORD"),
    ],
)
def test_bad_config_exits_cleanly(overrides: dict[str, str], expected: str) -> None:
    result = subprocess.run(
        _cmd(),
        input="",
        capture_output=True,
        env=_env(**overrides),
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert expected in result.stderr
    assert "my-real-password" not in result.stderr


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_sdk_client_over_stdio(mode: str) -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "bluesky_mcp"], env=_env())
    async with Client(params, mode=mode) as client:
        tools = await client.list_tools()
    assert "get_profile" in {t.name for t in tools.tools}


def test_unwritable_audit_log_exits_cleanly(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    result = subprocess.run(
        _cmd(),
        input="",
        capture_output=True,
        env=_env(BLUESKY_MODE="write", BLUESKY_AUDIT_LOG=str(blocker / "audit.jsonl")),
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "BLUESKY_AUDIT_LOG: cannot write" in result.stderr


def test_entry_point_serves_http() -> None:
    """The same entry point with BLUESKY_TRANSPORT=http: stdout stays empty, logs on stderr."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "k" * 40
    proc = subprocess.Popen(
        _cmd(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(BLUESKY_TRANSPORT="http", BLUESKY_HTTP_PORT=str(port), BLUESKY_HTTP_TOKEN=token),
        text=True,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                denied = httpx2.post(url, json={})
                break
            except httpx2.ConnectError:
                assert time.monotonic() < deadline, "HTTP server did not start"
                time.sleep(0.1)
        assert denied.status_code == 401
        ok = httpx2.post(
            url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"},
                },
            },
            headers={
                "authorization": f"Bearer {token}",
                "accept": "application/json, text/event-stream",
            },
        )
        assert ok.status_code == 200
    finally:
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=20)
    assert stdout == ""
    assert '"transport": "http"' in stderr
    assert token not in stderr
