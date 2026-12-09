from __future__ import annotations

import json
import logging
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bluesky_mcp.config import ConfigError
from bluesky_mcp.models import Draft, DraftPost, PostPreview
from bluesky_mcp.safety import (
    MAX_PREVIEWS,
    AuditLog,
    BudgetExceededError,
    PreviewError,
    PreviewStore,
    WriteBudget,
    preview_id_of,
)

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def draft(text: str) -> Draft:
    return Draft(parts=[DraftPost(text=text)])


def stored(store: PreviewStore, text: str) -> str:
    d = draft(text)
    pid = preview_id_of(d)
    store.put(d, PostPreview(preview_id=pid, expires_at=store.expiry(), parts=[]))
    return pid


def test_preview_id_is_a_content_hash() -> None:
    assert preview_id_of(draft("a")) == preview_id_of(draft("a"))
    assert preview_id_of(draft("a")) != preview_id_of(draft("b"))
    assert len(preview_id_of(draft("a"))) == 64


def test_store_rejects_a_preview_that_does_not_match_its_draft() -> None:
    store = PreviewStore()
    preview = PostPreview(preview_id="0" * 64, expires_at=T0, parts=[])
    with pytest.raises(ValueError, match="does not match"):
        store.put(draft("x"), preview)


def test_take_uses_a_preview_up() -> None:
    store = PreviewStore(clock=Clock())
    pid = stored(store, "x")
    assert store.peek(pid).draft == draft("x")
    assert store.take(pid).draft == draft("x")
    with pytest.raises(PreviewError, match="Unknown"):
        store.take(pid)


def test_expired_previews_are_refused_and_pruned() -> None:
    clock = Clock()
    store = PreviewStore(clock=clock)
    old = stored(store, "old")
    clock.now += timedelta(minutes=10)
    with pytest.raises(PreviewError, match="expired"):
        store.peek(old)
    stored(store, "new")  # storing prunes expired previews
    with pytest.raises(PreviewError, match="Unknown"):
        store.peek(old)


def test_store_keeps_at_most_max_previews() -> None:
    store = PreviewStore(clock=Clock())
    first = stored(store, "0")
    for i in range(1, MAX_PREVIEWS + 1):
        stored(store, str(i))
    with pytest.raises(PreviewError):
        store.peek(first)
    store.peek(stored(store, "last"))


def test_budget_sliding_window_and_refund() -> None:
    clock = Clock()
    budget = WriteBudget(3, clock=clock)
    budget.reserve(2)
    clock.now += timedelta(minutes=30)
    budget.reserve(1)
    assert budget.remaining() == 0
    with pytest.raises(BudgetExceededError, match=r"frees up at 13:00 UTC"):
        budget.reserve(1)
    with pytest.raises(BudgetExceededError, match=r"needs 4 writes but the budget is 3"):
        budget.reserve(4)
    budget.refund(1)
    assert budget.remaining() == 1
    clock.now = T0 + timedelta(hours=1)
    assert budget.remaining() == 3  # the first two expired, the refunded one is gone


def test_zero_budget_refuses_all_writes() -> None:
    with pytest.raises(BudgetExceededError):
        WriteBudget(0).reserve(1)


def test_audit_log_without_a_file_logs_to_stderr(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="bluesky_mcp.audit")
    AuditLog(None, clock=Clock()).record(tool="like_post", target="at://x", result="ok")
    (record,) = caplog.records
    assert getattr(record, "audit") == {  # noqa: B009 - set via logging ``extra``
        "time": "2026-12-09T12:00:00Z",
        "tool": "like_post",
        "target": "at://x",
        "result": "ok",
    }


def test_audit_log_appends_json_lines(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "audit.jsonl"
    log = AuditLog(path, clock=Clock())
    log.record(tool="publish_post", target="(new post)", result="ok", preview_id="ab")
    log.record(tool="delete_post", target="at://x", result="declined")
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["result"] for e in entries] == ["ok", "declined"]
    assert entries[0]["preview_id"] == "ab"


def test_audit_log_write_failure_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    path.unlink()
    path.mkdir()  # now opening it as a file fails
    log.record(tool="like_post", target="at://x", result="ok")
    assert "failed to write the audit log" in caplog.text


def test_unwritable_audit_path_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    with pytest.raises(ConfigError, match="cannot write"):
        AuditLog(tmp_path / "file" / "audit.jsonl")


def test_existing_audit_file_is_made_private(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text("")
    path.chmod(0o644)
    AuditLog(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_audit_is_logged_even_above_info(caplog: pytest.LogCaptureFixture) -> None:
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.WARNING)  # as with BLUESKY_LOG_LEVEL=WARNING
    try:
        AuditLog(None).record(tool="like_post", target="x", result="ok")
    finally:
        root.setLevel(level)
    assert any(r.name == "bluesky_mcp.audit" for r in caplog.records)


def test_singular_budget_message() -> None:
    budget = WriteBudget(1)
    budget.reserve(1)
    with pytest.raises(BudgetExceededError, match=r"\(1 write per hour\)"):
        budget.reserve(1)


def test_audit_log_refuses_a_symlink(tmp_path: Path) -> None:
    """A link planted at the path must not redirect writes or chmod its target."""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n")
    victim.chmod(0o644)
    link = tmp_path / "audit.jsonl"
    link.symlink_to(victim)
    with pytest.raises(ConfigError, match="BLUESKY_AUDIT_LOG"):
        AuditLog(link)
    assert victim.read_text() == "keep\n"
    assert stat.S_IMODE(victim.stat().st_mode) == 0o644


def test_audit_log_refuses_a_link_swapped_in_later(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    victim = tmp_path / "victim.txt"
    victim.write_text("")
    path.unlink()
    path.symlink_to(victim)
    log.record(tool="like_post", target="at://x", result="ok")
    assert victim.read_text() == ""
    assert "failed to write the audit log" in caplog.text
