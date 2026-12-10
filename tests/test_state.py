"""State that outlives the process: write budget and audit trail in SQLite."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mcp import Client
from mcp.types import TextResourceContents

from bluesky_mcp.config import ConfigError, Mode, Settings, load_settings
from bluesky_mcp.safety import AuditLog, BudgetExceededError, WriteBudget
from bluesky_mcp.server import build_server
from bluesky_mcp.state import DB_NAME, StateDB, default_data_dir
from tests.fakes import FakeBluesky, post_info

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def budget(
    folder: Path, per_hour: int = 3, account: str = "me", clock: Clock | None = None
) -> WriteBudget:
    return WriteBudget(per_hour, store=StateDB(folder), account=account, clock=clock or Clock())


def test_budget_survives_a_restart(tmp_path: Path) -> None:
    budget(tmp_path).reserve(2)
    assert budget(tmp_path).remaining() == 1  # a new process, the same file


def test_two_processes_share_one_budget(tmp_path: Path) -> None:
    first, second = budget(tmp_path), budget(tmp_path)
    first.reserve(2)
    with pytest.raises(BudgetExceededError, match="Write budget reached"):
        second.reserve(2)
    second.reserve(1)
    assert first.remaining() == 0


def test_accounts_have_their_own_budget(tmp_path: Path) -> None:
    budget(tmp_path, account="alice").reserve(3)
    assert budget(tmp_path, account="bob").remaining() == 3


def test_refund_and_expiry(tmp_path: Path) -> None:
    clock = Clock()
    b = budget(tmp_path, clock=clock)
    b.reserve(1)
    clock.now += timedelta(minutes=30)
    b.reserve(2)
    b.refund(1)  # the latest one goes back
    assert b.remaining() == 1
    assert b.next_free_at() == T0 + timedelta(hours=1)
    clock.now = T0 + timedelta(hours=1)  # the first write leaves the window
    assert b.remaining() == 2
    clock.now += timedelta(hours=1)
    assert (b.remaining(), b.next_free_at()) == (3, None)


def test_audit_trail_is_kept(tmp_path: Path) -> None:
    audit = AuditLog(None, store=StateDB(tmp_path), account="me", clock=Clock())
    audit.record(tool="like_post", target="at://x", result="ok", record_uri="at://like")
    audit.record(tool="publish_post", target="at://y", result="declined", preview_id="p1")
    entries = StateDB(tmp_path).audit_entries("me")
    assert entries == [
        {
            "time": "2026-12-10T12:00:00Z",
            "tool": "like_post",
            "target": "at://x",
            "result": "ok",
            "record_uri": "at://like",
        },
        {
            "time": "2026-12-10T12:00:00Z",
            "tool": "publish_post",
            "target": "at://y",
            "result": "declined",
            "preview_id": "p1",
        },
    ]


def test_state_file_is_private(tmp_path: Path) -> None:
    folder = tmp_path / "state"
    StateDB(folder)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / DB_NAME).stat().st_mode) == 0o600


def test_state_file_refuses_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.db"
    target.write_bytes(b"")
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / DB_NAME).symlink_to(target)
    with pytest.raises(ConfigError, match="BLUESKY_DATA_DIR: cannot use"):
        StateDB(folder)


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("darwin", {"HOME": "/Users/a"}, "/Users/a/Library/Application Support/bluesky-mcp"),
        ("linux", {"HOME": "/home/a"}, "/home/a/.local/state/bluesky-mcp"),
        ("linux", {"HOME": "/home/a", "XDG_STATE_HOME": "/s"}, "/s/bluesky-mcp"),
        ("win32", {"HOME": "/h", "LOCALAPPDATA": "/l"}, "/l/bluesky-mcp"),
        ("win32", {"HOME": "/h"}, "/h/AppData/Local/bluesky-mcp"),
    ],
)
def test_default_data_dir(platform: str, env: dict[str, str], expected: str) -> None:
    assert default_data_dir(env, platform) == Path(expected)


def test_data_dir_setting() -> None:
    assert load_settings({"BLUESKY_DATA_DIR": "OFF"}).data_dir == "off"
    assert load_settings({"BLUESKY_DATA_DIR": "/srv/state"}).data_dir == Path("/srv/state")
    with pytest.raises(ConfigError, match="BLUESKY_DATA_DIR: must be an absolute path"):
        load_settings({"BLUESKY_DATA_DIR": "state"})


async def remaining_after_like(settings: Settings) -> int:
    fake = FakeBluesky()
    liked = post_info("p1", "bob")
    fake.post_infos[liked.uri] = liked
    async with Client(build_server(settings, client=fake)) as c:
        result = await c.call_tool("like_post", {"post": liked.uri})
        assert not result.is_error, result.content
        budget_text = await c.read_resource("bluesky://budget")
    content = budget_text.contents[0]
    assert isinstance(content, TextResourceContents)
    remaining: int = json.loads(content.text)["remaining"]
    return remaining


async def test_server_budget_survives_a_restart(settings: Settings, tmp_path: Path) -> None:
    writes = settings.model_copy(
        update={"mode": Mode.WRITE, "write_budget_per_hour": 5, "data_dir": tmp_path}
    )
    assert await remaining_after_like(writes) == 4
    assert await remaining_after_like(writes) == 3  # a second server, the same state


async def test_data_dir_off_keeps_state_in_memory(settings: Settings, tmp_path: Path) -> None:
    writes = settings.model_copy(
        update={"mode": Mode.WRITE, "write_budget_per_hour": 5, "data_dir": "off"}
    )
    assert await remaining_after_like(writes) == 4
    assert await remaining_after_like(writes) == 4
    assert not any(tmp_path.iterdir())  # noqa: ASYNC240 - a test, one tiny folder


def test_read_only_creates_no_state(settings: Settings, private_data_dir: Path) -> None:
    build_server(settings, client=FakeBluesky())
    assert not any(private_data_dir.iterdir())


def test_audit_survives_a_broken_state_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = StateDB(tmp_path)
    audit = AuditLog(None, store=store, account="me")
    store.close()  # every later query fails
    audit.record(tool="like_post", target="at://x", result="ok")  # logged, not raised
    assert "failed to write the audit trail" in caplog.text
