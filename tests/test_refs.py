from __future__ import annotations

import pytest

from bluesky_mcp.params import InvalidArgumentError
from bluesky_mcp.refs import (
    FEED,
    LIST,
    STARTER_PACK,
    PostRef,
    RecordKind,
    parse_actor,
    parse_post,
    parse_record,
    post_web_url,
    profile_web_url,
    record_web_url,
    rkey_of,
)

DID = "did:plc:z72i7hdynmk6r22z27h6tvur"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("alice.bsky.social", "alice.bsky.social"),
        ("@Alice.Bsky.Social", "alice.bsky.social"),
        ("  alice.example.com ", "alice.example.com"),
        (DID, DID),
        ("did:web:example.com", "did:web:example.com"),
        ("https://bsky.app/profile/alice.bsky.social", "alice.bsky.social"),
        ("https://bsky.app/profile/alice.bsky.social/post/3kabc", "alice.bsky.social"),
        (f"bsky.app/profile/{DID}", DID),
        ("https://www.bsky.app/profile/Alice.bsky.social/", "alice.bsky.social"),
    ],
)
def test_parse_actor(value: str, expected: str) -> None:
    assert parse_actor(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "alice",
        "not a handle",
        "did:plc:",
        "https://evil.example/profile/alice.bsky.social",
        "https://bsky.app/search?q=x",
        "javascript:alert(1)",
        "x" * 3000,
    ],
)
def test_parse_actor_invalid(value: str) -> None:
    with pytest.raises(InvalidArgumentError, match="actor"):
        parse_actor(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "https://bsky.app/profile/alice.bsky.social/post/3kabc",
            PostRef("alice.bsky.social", "3kabc"),
        ),
        (f"https://bsky.app/profile/{DID}/post/3kabc?ref=x", PostRef(DID, "3kabc")),
        (f"at://{DID}/app.bsky.feed.post/3kabc", PostRef(DID, "3kabc")),
        ("at://Alice.bsky.social/app.bsky.feed.post/3kabc", PostRef("alice.bsky.social", "3kabc")),
        ("bsky.app/profile/alice.bsky.social/post/3kabc", PostRef("alice.bsky.social", "3kabc")),
    ],
)
def test_parse_post(value: str, expected: PostRef) -> None:
    assert parse_post(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "3kabc",
        f"at://{DID}/app.bsky.feed.like/3kabc",
        f"at://{DID}/app.bsky.feed.post",
        "at://not valid/app.bsky.feed.post/3kabc",
        "https://bsky.app/profile/alice.bsky.social",
        "https://bsky.app/profile/alice.bsky.social/post/bad rkey",
        "https://example.com/profile/alice.bsky.social/post/3kabc",
        "ftp://bsky.app/profile/alice.bsky.social/post/3kabc",
    ],
)
def test_parse_post_invalid(value: str) -> None:
    with pytest.raises(InvalidArgumentError, match="post"):
        parse_post(value)


def test_post_ref_helpers() -> None:
    ref = PostRef(DID, "3kabc")
    assert ref.is_resolved
    assert not PostRef("alice.bsky.social", "3kabc").is_resolved
    assert ref.at_uri() == f"at://{DID}/app.bsky.feed.post/3kabc"


def test_urls() -> None:
    uri = f"at://{DID}/app.bsky.feed.post/3kabc"
    assert rkey_of(uri) == "3kabc"
    assert post_web_url(uri, "alice.bsky.social") == (
        "https://bsky.app/profile/alice.bsky.social/post/3kabc"
    )
    assert profile_web_url(DID) == f"https://bsky.app/profile/{DID}"


# --- found in the security audit (2026-12-09) -------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "https://bsky.app/profile/alice.bsky.social/post/..",
        "https://bsky.app/profile/alice.bsky.social/post/.",
        "at://did:plc:abc/app.bsky.feed.post/.",
        # userinfo: a reader sees evil.example, urlsplit sees bsky.app
        "https://evil.example@bsky.app/profile/alice.bsky.social/post/p1",
        "https://evil.example\\@bsky.app/profile/alice.bsky.social/post/p1",
    ],
)
def test_rejects_tricky_post_refs(value: str) -> None:
    with pytest.raises(InvalidArgumentError):
        parse_post(value)


def test_rejects_non_ascii_handles() -> None:
    """The Kelvin sign lowercases to "k": it must not pass as kelly.bsky.social."""
    with pytest.raises(InvalidArgumentError):
        parse_actor("\u212aelly.bsky.social")


@pytest.mark.parametrize(
    ("value", "kind", "uri"),
    [
        (
            "https://bsky.app/profile/alice.bsky.social/feed/mcp",
            FEED,
            "at://alice.bsky.social/app.bsky.feed.generator/mcp",
        ),
        (
            "at://did:plc:a/app.bsky.feed.generator/mcp",
            FEED,
            "at://did:plc:a/app.bsky.feed.generator/mcp",
        ),
        (
            "https://bsky.app/profile/did:plc:a/lists/3k",
            LIST,
            "at://did:plc:a/app.bsky.graph.list/3k",
        ),
        (
            "https://bsky.app/starter-pack/alice.bsky.social/3k",
            STARTER_PACK,
            "at://alice.bsky.social/app.bsky.graph.starterpack/3k",
        ),
        (
            "https://bsky.app/start/did:plc:a/3k",
            STARTER_PACK,
            "at://did:plc:a/app.bsky.graph.starterpack/3k",
        ),
    ],
)
def test_parse_record(value: str, kind: RecordKind, uri: str) -> None:
    assert parse_record(value, kind).at_uri() == uri


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("", FEED),
        ("https://bsky.app/profile/alice.bsky.social/post/3k", FEED),
        ("at://did:plc:a/app.bsky.graph.list/3k", FEED),
        ("at://did:plc:a/app.bsky.feed.generator/bad key", FEED),
        ("https://bsky.app/profile/alice.bsky.social/feed/mcp", LIST),
        ("https://example.com/profile/a/feed/b", FEED),
        ("feed", FEED),
    ],
)
def test_parse_record_rejects(value: str, kind: RecordKind) -> None:
    with pytest.raises(InvalidArgumentError, match=kind.what.replace(" ", "_")):
        parse_record(value, kind)


def test_record_web_url() -> None:
    assert record_web_url("at://did:plc:a/app.bsky.graph.list/3k", LIST) == (
        "https://bsky.app/profile/did:plc:a/lists/3k"
    )
    assert record_web_url("at://did:plc:a/app.bsky.graph.starterpack/3k", STARTER_PACK, "a.b") == (
        "https://bsky.app/starter-pack/a.b/3k"
    )
    assert "starter-pack/<handle>" in STARTER_PACK.hint
