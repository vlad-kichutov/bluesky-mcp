"""Server-side write safety: preview store, write budget and audit log.

These hold no matter what the model or the client does. Tool annotations and
client-side permission prompts are hints on top; they are never relied upon.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import sqlite3
import stat
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from bluesky_mcp.config import ConfigError
from bluesky_mcp.confirm_page import ConfirmPage
from bluesky_mcp.models import Draft, PostPreview
from bluesky_mcp.state import StateDB

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("bluesky_mcp.audit")
audit_logger.setLevel(logging.INFO)  # audit entries are kept whatever BLUESKY_LOG_LEVEL says

Clock = Callable[[], datetime]

PREVIEW_TTL = timedelta(minutes=10)
MAX_PREVIEWS = 100
"""Previews kept at most; the oldest are dropped first."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class WriteRefusedError(Exception):
    """A write was refused by a safety rule. The message says what to do instead."""


class PreviewError(WriteRefusedError):
    """The preview_id is unknown, used, expired or does not match its content."""


class BudgetExceededError(WriteRefusedError):
    """The hourly write budget is spent."""


class ConfirmationError(WriteRefusedError):
    """Confirmation is required (strict mode) but the client cannot ask the user."""


class DeclinedError(WriteRefusedError):
    """The user declined or cancelled the confirmation."""


class StateChangedError(WriteRefusedError):
    """The target changed between the confirmation step and the write."""


class NotAllowedError(WriteRefusedError):
    """The action is never allowed, e.g. deleting another account's post."""


# --- previews -----------------------------------------------------------------------


def preview_id_of(draft: Draft) -> str:
    """SHA-256 of the canonical JSON of everything that will be written."""
    canonical = json.dumps(draft.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredPreview:
    draft: Draft
    preview: PostPreview


class PreviewStore:
    """One-time previews in process memory, valid for ``ttl``.

    ``publish_post`` can only write a draft that ``prepare_post`` stored here,
    and only once. The id is the hash of the draft, re-checked when taken.
    """

    def __init__(self, *, ttl: timedelta = PREVIEW_TTL, clock: Clock = _utcnow) -> None:
        self._ttl = ttl
        self._clock = clock
        self._items: dict[str, StoredPreview] = {}

    def expiry(self) -> datetime:
        """When a preview stored now expires."""
        return self._clock() + self._ttl

    def put(self, draft: Draft, preview: PostPreview) -> None:
        if preview.preview_id != preview_id_of(draft):
            raise ValueError("preview_id does not match the draft")  # programming error
        self._prune()
        self._items.pop(preview.preview_id, None)  # re-preparing renews it
        self._items[preview.preview_id] = StoredPreview(draft, preview)
        while len(self._items) > MAX_PREVIEWS:
            del self._items[next(iter(self._items))]

    def peek(self, preview_id: str) -> StoredPreview:
        """The stored preview, without using it up."""
        stored = self._items.get(preview_id)
        if stored is None:
            raise PreviewError(
                "Unknown preview_id: it was never issued, was already used, or the server "
                "restarted. Call prepare_post again and show the new preview to the user."
            )
        if self._clock() >= stored.preview.expires_at:
            raise PreviewError(
                "This preview has expired (previews are valid for 10 minutes). "
                "Call prepare_post again and show the new preview to the user."
            )
        return stored

    def take(self, preview_id: str) -> StoredPreview:
        """Use up a preview: it can never be published again."""
        stored = self.peek(preview_id)
        del self._items[preview_id]
        if preview_id_of(stored.draft) != preview_id:  # pragma: no cover - defense in depth
            raise PreviewError("Preview content does not match its id. Call prepare_post again.")
        return stored

    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, v in self._items.items() if now >= v.preview.expires_at]:
            del self._items[key]


# --- write budget ---------------------------------------------------------------------


class WriteBudget:
    """At most ``per_hour`` writes in any sliding hour.

    Every record counts: a thread of five posts is five writes. Reservation
    happens before writing, synchronously, so concurrent calls cannot overspend.
    With a ``store`` the spends outlive the process and are shared with other
    processes for the same account; without one they live in memory.
    """

    WINDOW = timedelta(hours=1)

    def __init__(
        self,
        per_hour: int,
        *,
        clock: Clock = _utcnow,
        store: StateDB | None = None,
        account: str = "",
    ) -> None:
        self.per_hour = per_hour
        self._clock = clock
        self._store = store
        self._account = account
        self._spent: deque[datetime] = deque()

    def _window(self) -> list[datetime]:
        """Times of the writes in the last hour, oldest first."""
        cutoff = self._clock() - self.WINDOW
        if self._store is not None:
            self._store.forget_spends(self._account, cutoff)
            return self._store.spends(self._account, cutoff)
        while self._spent and self._spent[0] <= cutoff:
            self._spent.popleft()
        return list(self._spent)

    def remaining(self) -> int:
        return max(0, self.per_hour - len(self._window()))

    def next_free_at(self) -> datetime | None:
        """When the oldest write in the window expires; None if nothing is spent."""
        spent = self._window()
        return spent[0] + self.WINDOW if spent else None

    def reserve(self, n: int = 1) -> None:
        """Count ``n`` writes now, or raise if they do not fit in the budget."""
        with self._store.transaction() if self._store is not None else nullcontext():
            spent = self._window()
            if n > self.per_hour - len(spent):
                if self.per_hour == 0:
                    raise BudgetExceededError(
                        "Writes are disabled (BLUESKY_WRITE_BUDGET_PER_HOUR=0). Do not retry."
                    )
                if n > self.per_hour:
                    raise BudgetExceededError(
                        f"This needs {n} writes but the budget is {self.per_hour} per hour "
                        "(BLUESKY_WRITE_BUDGET_PER_HOUR). Split it into smaller steps."
                    )
                free_at = spent[len(spent) - self.per_hour + n - 1] + self.WINDOW
                raise BudgetExceededError(
                    f"Write budget reached ({_writes(self.per_hour)} per hour). "
                    f"It frees up at {free_at.strftime('%H:%M')} UTC. Do not retry before then."
                )
            now = [self._clock()] * n
            if self._store is not None:
                self._store.add_spends(self._account, now)
            else:
                self._spent.extend(now)

    def refund(self, n: int) -> None:
        """Give back writes that were reserved but never attempted."""
        if self._store is not None:
            self._store.remove_latest_spends(self._account, n)
            return
        for _ in range(min(n, len(self._spent))):
            self._spent.pop()


def _writes(n: int) -> str:
    return f"{n} write" if n == 1 else f"{n} writes"


# --- audit log --------------------------------------------------------------------------

AuditResult = Literal["ok", "error", "declined", "refused"]


class AuditLog:
    """One JSON line per write attempt: time, tool, target, preview hash, result.

    Always logged to stderr; also kept in the state file if there is one, and
    appended to ``path`` if configured (mode 0600). Post text and secrets are
    never recorded.
    """

    def __init__(
        self,
        path: Path | None,
        *,
        clock: Clock = _utcnow,
        store: StateDB | None = None,
        account: str = "",
    ) -> None:
        self._path = path
        self._clock = clock
        self._store = store
        self._account = account
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = self._open()
                try:
                    os.fchmod(fd, 0o600)  # O_CREAT's mode only applies to new files
                finally:
                    os.close(fd)
            except OSError as exc:
                raise ConfigError(
                    f"BLUESKY_AUDIT_LOG: cannot write to {path}: {exc.strerror}"
                ) from None

    def _open(self) -> int:
        """Open for appending; refuse symlinks and anything not a regular file of ours.

        Otherwise a link planted at the path (e.g. in a shared /tmp) would make the
        server chmod and append to a file the link points to.
        """
        assert self._path is not None  # noqa: S101 - only called when a path is set
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self._path, flags, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            raise OSError(errno.EPERM, "not a regular file owned by this user")
        return fd

    def record(
        self,
        *,
        tool: str,
        target: str,
        result: AuditResult,
        preview_id: str | None = None,
        record_uri: str | None = None,
        detail: str | None = None,
    ) -> None:
        entry: dict[str, str] = {
            "time": self._clock().isoformat(timespec="seconds").replace("+00:00", "Z"),
            "tool": tool,
            "target": target,
            "result": result,
        }
        if preview_id:
            entry["preview_id"] = preview_id
        if record_uri:
            entry["record_uri"] = record_uri
        if detail:
            entry["detail"] = detail
        audit_logger.info("audit", extra={"audit": entry})
        if self._store is not None:
            try:
                self._store.add_audit(self._account, entry)
            except sqlite3.Error:
                logger.exception("failed to write the audit trail")
        if self._path is None:
            return
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        try:
            fd = self._open()
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            logger.exception("failed to write the audit log")


@dataclass(frozen=True, slots=True)
class WriteSafety:
    """The safety state shared by all write tools of one server."""

    previews: PreviewStore
    budget: WriteBudget
    audit: AuditLog
    require_confirmation: bool = False
    page: ConfirmPage | None = None
    """Local confirmation page for clients that cannot ask; None if not local."""
    open_page: bool = False
    """BLUESKY_CONFIRM_PAGE: open the page in the browser for clients without elicitation."""
    state: StateDB | None = None
    """The state file behind the budget and audit, if any; closed with the server."""
