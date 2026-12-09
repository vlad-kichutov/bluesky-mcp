from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from bluesky_mcp.log import MASK, configure_logging
from tests.conftest import FAKE_PASSWORD


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    buf = io.StringIO()
    configure_logging("DEBUG", secrets=[FAKE_PASSWORD, ""], stream=buf)
    yield buf
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in saved_handlers:
        root.addHandler(h)
    root.setLevel(saved_level)


def _lines(buf: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def test_json_lines_with_extras(stream: io.StringIO) -> None:
    logging.getLogger("bluesky_mcp.x").info("hello %s", "world", extra={"tool": "get_profile"})
    (rec,) = _lines(stream)
    assert rec["level"] == "INFO"
    assert rec["logger"] == "bluesky_mcp.x"
    assert rec["msg"] == "hello world"
    assert rec["tool"] == "get_profile"
    assert rec["ts"].endswith("+00:00")


def test_masks_secret_in_message_args_and_extras(stream: io.StringIO) -> None:
    log = logging.getLogger("t")
    log.warning("login with %s", FAKE_PASSWORD, extra={"detail": f"pw={FAKE_PASSWORD}"})
    log.error(f"direct {FAKE_PASSWORD}")
    out = stream.getvalue()
    assert FAKE_PASSWORD not in out
    first, second = _lines(stream)
    assert first["msg"] == f"login with {MASK}"
    assert first["detail"] == f"pw={MASK}"
    assert second["msg"] == f"direct {MASK}"


def test_masks_secret_in_traceback(stream: io.StringIO) -> None:
    try:
        raise RuntimeError(f"auth failed for {FAKE_PASSWORD}")
    except RuntimeError:
        logging.getLogger("t").exception("boom")
    out = stream.getvalue()
    assert FAKE_PASSWORD not in out
    (rec,) = _lines(stream)
    assert "RuntimeError" in rec["exc"]
    assert MASK in rec["exc"]


def test_level_filtering() -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    buf = io.StringIO()
    try:
        configure_logging("WARNING", stream=buf)
        logging.getLogger("t").info("hidden")
        logging.getLogger("t").warning("shown")
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)
    assert [r["msg"] for r in _lines(buf)] == ["shown"]


def test_masks_secret_inside_container_extras(stream: io.StringIO) -> None:
    log = logging.getLogger("bluesky_mcp.test")
    log.info("dict", extra={"d": {"k": FAKE_PASSWORD}, "l": [FAKE_PASSWORD], "n": 3})
    (line,) = _lines(stream)
    assert FAKE_PASSWORD not in json.dumps(line)
    assert line["n"] == 3
