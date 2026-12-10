from __future__ import annotations

from pathlib import Path

import pytest

from bluesky_mcp.config import Settings

# A syntactically valid but fake app password, used only in tests.
FAKE_PASSWORD = "abcd-efgh-ijkl-mnop"
FAKE_ENV = {"BLUESKY_HANDLE": "test.bsky.social", "BLUESKY_APP_PASSWORD": FAKE_PASSWORD}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live",
        action="store_true",
        default=False,
        help="run tests that talk to the real Bluesky network (needs a test account in env)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-live"):
        return
    skip_live = pytest.mark.skip(reason="live test: pass --run-live to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture
def settings() -> Settings:
    return Settings.model_validate({"handle": "test.bsky.social", "app_password": FAKE_PASSWORD})


@pytest.fixture(autouse=True)
def private_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Every test gets its own state folder: tests never touch the user's real one."""
    folder = tmp_path_factory.mktemp("data")
    monkeypatch.setattr("bluesky_mcp.server.default_data_dir", lambda: folder)
    return folder


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test must never open the user's browser."""

    def refuse(url: str, *args: object, **kwargs: object) -> bool:
        raise AssertionError(f"a test tried to open a browser at {url}")

    monkeypatch.setattr("webbrowser.open", refuse)
