from __future__ import annotations

from pathlib import Path

import pytest

from bluesky_mcp.config import ConfigError, Mode, load_settings
from tests.conftest import FAKE_ENV, FAKE_PASSWORD


def test_defaults() -> None:
    s = load_settings(FAKE_ENV)
    assert s.handle == "test.bsky.social"
    assert s.app_password is not None
    assert s.app_password.get_secret_value() == FAKE_PASSWORD
    assert s.mode is Mode.READ_ONLY
    assert s.write_budget_per_hour == 30
    assert s.require_confirmation is False
    assert s.audit_log is None
    assert s.log_level == "INFO"


def test_all_options() -> None:
    s = load_settings(
        {
            **FAKE_ENV,
            "BLUESKY_HANDLE": " @Test.BSKY.social ",
            "BLUESKY_MODE": "FULL",
            "BLUESKY_WRITE_BUDGET_PER_HOUR": "5",
            "BLUESKY_REQUIRE_CONFIRMATION": "true",
            "BLUESKY_AUDIT_LOG": "/tmp/audit.jsonl",  # noqa: S108
            "BLUESKY_LOG_LEVEL": "debug",
        }
    )
    assert s.handle == "test.bsky.social"
    assert s.mode is Mode.FULL
    assert s.write_budget_per_hour == 5
    assert s.require_confirmation is True
    assert s.audit_log == Path("/tmp/audit.jsonl")  # noqa: S108
    assert s.log_level == "DEBUG"


@pytest.mark.parametrize("mode", ["read_only", "write", "full"])
def test_modes(mode: str) -> None:
    assert load_settings({**FAKE_ENV, "BLUESKY_MODE": mode}).mode == Mode(mode)


def test_empty_optional_values_use_defaults() -> None:
    s = load_settings({**FAKE_ENV, "BLUESKY_MODE": "", "BLUESKY_AUDIT_LOG": "  "})
    assert s.mode is Mode.READ_ONLY
    assert s.audit_log is None


@pytest.mark.parametrize("missing", ["BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD"])
def test_missing_required(missing: str) -> None:
    env = {k: v for k, v in FAKE_ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing) as exc:
        load_settings(env)
    # Installed with uvx there is no .env.example: point at the README instead.
    assert "README" in str(exc.value)
    assert ".env.example" not in str(exc.value)


@pytest.mark.parametrize(
    "password",
    [
        "hunter2",
        "my-main-account-password",
        "ABCD-EFGH-IJKL-MNOP",
        "abcd-efgh-ijkl",
        "abcd-efgh-ijkl-mnop-qrst",
        "abcdefghijklmnop",
        "abcd_efgh_ijkl_mnop",
    ],
)
def test_rejects_non_app_password_without_echoing_it(password: str) -> None:
    with pytest.raises(ConfigError) as info:
        load_settings({**FAKE_ENV, "BLUESKY_APP_PASSWORD": password})
    message = str(info.value)
    assert "BLUESKY_APP_PASSWORD" in message
    assert "xxxx-xxxx-xxxx-xxxx" in message
    assert password not in message
    assert info.value.__cause__ is None


@pytest.mark.parametrize("handle", ["not a handle", "nodot", "-bad.bsky.social", "a..b"])
def test_rejects_bad_handle(handle: str) -> None:
    with pytest.raises(ConfigError, match="BLUESKY_HANDLE"):
        load_settings({**FAKE_ENV, "BLUESKY_HANDLE": handle})


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("BLUESKY_MODE", "admin"),
        ("BLUESKY_WRITE_BUDGET_PER_HOUR", "-1"),
        ("BLUESKY_WRITE_BUDGET_PER_HOUR", "lots"),
        ("BLUESKY_REQUIRE_CONFIRMATION", "maybe"),
        ("BLUESKY_LOG_LEVEL", "LOUD"),
    ],
)
def test_rejects_bad_option(var: str, value: str) -> None:
    with pytest.raises(ConfigError, match=var):
        load_settings({**FAKE_ENV, var: value})


def test_password_hidden_in_repr() -> None:
    s = load_settings(FAKE_ENV)
    assert FAKE_PASSWORD not in repr(s)
    assert FAKE_PASSWORD not in str(s)
    assert FAKE_PASSWORD not in s.model_dump_json()


def test_media_settings(tmp_path: Path) -> None:
    s = load_settings({**FAKE_ENV, "BLUESKY_MEDIA_DIR": str(tmp_path), "BLUESKY_REQUIRE_ALT": "0"})
    assert s.media_dir == tmp_path
    assert s.require_alt is False
    defaults = load_settings(FAKE_ENV)
    assert defaults.media_dir is None
    assert defaults.require_alt is True


@pytest.mark.parametrize("value", ["relative/dir", "/does/not/exist", "FILE"])
def test_media_dir_must_be_an_existing_absolute_folder(tmp_path: Path, value: str) -> None:
    file = tmp_path / "f"
    file.write_text("x")
    with pytest.raises(ConfigError, match="BLUESKY_MEDIA_DIR"):
        load_settings({**FAKE_ENV, "BLUESKY_MEDIA_DIR": str(file) if value == "FILE" else value})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", {"core"}),
        ("social", {"core", "social"}),
        (" Social , FEEDS,social ", {"core", "social", "feeds"}),
        ("all", {"core", "social", "feeds", "lists", "analytics"}),
        ("all,dm", {"core", "social", "feeds", "lists", "analytics", "dm"}),
        ("core", {"core"}),
    ],
)
def test_toolsets(value: str, expected: set[str]) -> None:
    s = load_settings({**FAKE_ENV, "BLUESKY_TOOLSETS": value})
    assert {t.value for t in s.toolsets} == expected


def test_unknown_toolset() -> None:
    with pytest.raises(ConfigError, match="BLUESKY_TOOLSETS: unknown toolset 'chats'"):
        load_settings({**FAKE_ENV, "BLUESKY_TOOLSETS": "social,chats"})
