"""Normalization of references to Bluesky objects.

Users and models refer to things in many ways. This module turns all of them
into one canonical form, with a clear error when the input is invalid:

* account: ``alice.bsky.social``, ``@alice.bsky.social``, ``did:plc:...``,
  ``https://bsky.app/profile/alice.bsky.social``;
* post: ``https://bsky.app/profile/<handle|did>/post/<rkey>`` or
  ``at://<handle|did>/app.bsky.feed.post/<rkey>``.

Resolving a handle to a DID needs the network and happens in the client layer;
this module is pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from bluesky_mcp.params import InvalidArgumentError

# https://atproto.com/specs/handle
HANDLE_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
# https://atproto.com/specs/did
DID_RE = re.compile(r"^did:[a-z]+:[a-zA-Z0-9._:%-]*[a-zA-Z0-9._-]$")
# https://atproto.com/specs/record-key
RKEY_RE = re.compile(r"^[a-zA-Z0-9._:~-]{1,512}$")

POST_COLLECTION = "app.bsky.feed.post"
WEB_HOSTS = frozenset({"bsky.app", "www.bsky.app"})
WEB_BASE = "https://bsky.app"
MAX_REF_LEN = 2048

ACTOR_HINT = "Use a handle (alice.bsky.social), a DID (did:plc:...) or a bsky.app profile URL."
POST_HINT = (
    "Use a bsky.app post URL (https://bsky.app/profile/<handle>/post/<id>) "
    "or an AT-URI (at://<did>/app.bsky.feed.post/<id>)."
)


@dataclass(frozen=True, slots=True)
class PostRef:
    """A post, identified by its repo (handle or DID) and record key."""

    repo: str
    rkey: str

    @property
    def is_resolved(self) -> bool:
        return self.repo.startswith("did:")

    def at_uri(self) -> str:
        return f"at://{self.repo}/{POST_COLLECTION}/{self.rkey}"


def is_did(value: str) -> bool:
    return len(value) <= MAX_REF_LEN and DID_RE.fullmatch(value) is not None


def is_handle(value: str) -> bool:
    return HANDLE_RE.fullmatch(value) is not None


def is_rkey(value: str) -> bool:
    """A valid record key; "." and ".." are forbidden by the spec."""
    return RKEY_RE.fullmatch(value) is not None and value not in (".", "..")


def _normalize_repo(value: str) -> str | None:
    """Return a canonical handle (lowercase) or DID, or None if invalid."""
    value = value.strip().removeprefix("@")
    if not value.isascii():
        # Checked before lower(): "\u212a" (Kelvin sign) lowercases to "k".
        return None
    if is_did(value):
        return value
    lowered = value.lower()
    return lowered if is_handle(lowered) else None


def _web_path(value: str) -> list[str] | None:
    """Path segments of a bsky.app URL, or None if the value is not one."""
    if "://" not in value and not value.lower().startswith(("bsky.app/", "www.bsky.app/")):
        return None
    if "\\" in value:
        return None  # browsers read "\\" as "/", urlsplit does not: hosts would disagree
    url = urlsplit(value if "://" in value else f"https://{value}")
    if url.scheme not in ("http", "https") or (url.hostname or "") not in WEB_HOSTS:
        return None
    if "@" in url.netloc:
        return None  # https://evil.example@bsky.app/... : userinfo is never part of a link
    return [seg for seg in url.path.split("/") if seg]


def parse_actor(value: str) -> str:
    """Normalize an account reference to a handle or a DID.

    Raises:
        InvalidArgumentError: if the value is not a recognizable account reference.
    """
    value = value.strip()
    if not value or len(value) > MAX_REF_LEN:
        raise InvalidArgumentError(f"actor: empty or too long. {ACTOR_HINT}")
    segments = _web_path(value)
    if segments is not None:
        if len(segments) >= 2 and segments[0] == "profile":
            repo = _normalize_repo(segments[1])
            if repo:
                return repo
        raise InvalidArgumentError(f"actor: not a bsky.app profile URL. {ACTOR_HINT}")
    repo = _normalize_repo(value)
    if repo is None:
        raise InvalidArgumentError(f"actor: {value!r} is not a valid handle or DID. {ACTOR_HINT}")
    return repo


def parse_post(value: str) -> PostRef:
    """Parse a post reference (bsky.app URL or AT-URI).

    Raises:
        InvalidArgumentError: if the value is not a recognizable post reference.
    """
    value = value.strip()
    if not value or len(value) > MAX_REF_LEN:
        raise InvalidArgumentError(f"post: empty or too long. {POST_HINT}")

    if value.startswith("at://"):
        parts = value.removeprefix("at://").split("?")[0].split("#")[0].split("/")
        if len(parts) == 3 and parts[1] == POST_COLLECTION:
            repo = _normalize_repo(parts[0])
            if repo and is_rkey(parts[2]):
                return PostRef(repo, parts[2])
        raise InvalidArgumentError(f"post: {value!r} is not a post AT-URI. {POST_HINT}")

    segments = _web_path(value)
    if segments is not None:
        if len(segments) == 4 and segments[0] == "profile" and segments[2] == "post":
            repo = _normalize_repo(segments[1])
            if repo and is_rkey(segments[3]):
                return PostRef(repo, segments[3])
        raise InvalidArgumentError(f"post: not a bsky.app post URL. {POST_HINT}")

    raise InvalidArgumentError(f"post: {value!r} is not a post URL or AT-URI. {POST_HINT}")


def rkey_of(at_uri: str) -> str:
    """Record key (last path segment) of an AT-URI."""
    return at_uri.rstrip("/").rsplit("/", 1)[-1]


def post_web_url(at_uri: str, author: str) -> str:
    """bsky.app URL of a post, given its AT-URI and the author's handle or DID."""
    return f"{WEB_BASE}/profile/{author}/post/{rkey_of(at_uri)}"


def profile_web_url(actor: str) -> str:
    """bsky.app URL of a profile, given a handle or DID."""
    return f"{WEB_BASE}/profile/{actor}"


# --- other records: feeds, lists, starter packs --------------------------------------


@dataclass(frozen=True, slots=True)
class RecordRef:
    """A record such as a feed or list, by repo (handle or DID), collection and key."""

    repo: str
    collection: str
    rkey: str

    @property
    def is_resolved(self) -> bool:
        return self.repo.startswith("did:")

    def at_uri(self) -> str:
        return f"at://{self.repo}/{self.collection}/{self.rkey}"

    def with_repo(self, repo: str) -> RecordRef:
        return RecordRef(repo, self.collection, self.rkey)


@dataclass(frozen=True, slots=True)
class RecordKind:
    what: str
    collection: str
    web: str
    """bsky.app path: "feed" for /profile/<actor>/feed/<rkey>, "starter-pack" for
    /starter-pack/<actor>/<rkey>."""

    @property
    def hint(self) -> str:
        if self.web == "starter-pack":
            example = f"{WEB_BASE}/starter-pack/<handle>/<id>"
        else:
            example = f"{WEB_BASE}/profile/<handle>/{self.web}/<id>"
        return f"Use a bsky.app {self.what} URL ({example}) or an AT-URI (at://<did>/{self.collection}/<id>)."


FEED = RecordKind("feed", "app.bsky.feed.generator", "feed")
LIST = RecordKind("list", "app.bsky.graph.list", "lists")
STARTER_PACK = RecordKind("starter pack", "app.bsky.graph.starterpack", "starter-pack")


def parse_record(value: str, kind: RecordKind) -> RecordRef:
    """Parse a bsky.app URL or AT-URI of a record of ``kind``.

    Raises:
        InvalidArgumentError: if the value is not a reference to such a record.
    """
    value = value.strip()
    name = kind.what.replace(" ", "_")
    if not value or len(value) > MAX_REF_LEN:
        raise InvalidArgumentError(f"{name}: empty or too long. {kind.hint}")

    def ref(repo: str, rkey: str) -> RecordRef | None:
        normalized = _normalize_repo(repo)
        return (
            RecordRef(normalized, kind.collection, rkey) if normalized and is_rkey(rkey) else None
        )

    if value.startswith("at://"):
        parts = value.removeprefix("at://").split("?")[0].split("#")[0].split("/")
        found = ref(parts[0], parts[2]) if len(parts) == 3 and parts[1] == kind.collection else None
        if found:
            return found
        raise InvalidArgumentError(f"{name}: {value!r} is not a {kind.what} AT-URI. {kind.hint}")

    segments = _web_path(value)
    if segments is not None:
        found = None
        if (
            kind.web == "starter-pack"
            and len(segments) == 3
            and segments[0] in ("starter-pack", "start")
        ):
            found = ref(segments[1], segments[2])
        elif len(segments) == 4 and segments[0] == "profile" and segments[2] == kind.web:
            found = ref(segments[1], segments[3])
        if found:
            return found
        raise InvalidArgumentError(f"{name}: not a bsky.app {kind.what} URL. {kind.hint}")

    raise InvalidArgumentError(f"{name}: {value!r} is not a {kind.what} URL or AT-URI. {kind.hint}")


def record_web_url(at_uri: str, kind: RecordKind, actor: str | None = None) -> str:
    """bsky.app URL of a feed, list or starter pack, by its AT-URI."""
    repo = actor or at_uri.removeprefix("at://").split("/", 1)[0]
    if kind.web == "starter-pack":
        return f"{WEB_BASE}/starter-pack/{repo}/{rkey_of(at_uri)}"
    return f"{WEB_BASE}/profile/{repo}/{kind.web}/{rkey_of(at_uri)}"
