"""The release helpers in scripts/: version check, README tables, smoke test."""

from __future__ import annotations

import shutil
import sys
import tomllib
from pathlib import Path

import pytest
from scripts.check_release import ROOT, problems
from scripts.smoke import SmokeError, smoke
from scripts.tool_docs import README, render, updated_readme

FILES = ("pyproject.toml", "server.json", "README.md", "Dockerfile", "CHANGELOG.md")


def test_repository_is_consistent_for_its_own_version() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert problems(f"v{version}") == []


def test_mismatches_are_all_reported(tmp_path: Path) -> None:
    for name in FILES:
        shutil.copy(ROOT / name, tmp_path / name)
    (tmp_path / "README.md").write_text("no marker here")
    (tmp_path / "Dockerfile").write_text("FROM scratch")
    found = problems("v9.9.9", tmp_path)
    assert len(found) == 7, found  # 3 versions + image tag + marker + label + changelog
    assert any("mcp-name" in p for p in found)


@pytest.mark.parametrize("tag", ["0.1.0", "v0.1", "v0.1.0-dirty", "release"])
def test_bad_tags_are_refused(tag: str) -> None:
    assert problems(tag) == [f"tag {tag!r} is not v<MAJOR>.<MINOR>.<PATCH>"]


async def test_readme_tables_match_the_server() -> None:
    current = README.read_text()
    assert updated_readme(current, await render()) == current, (
        "README.md is stale: run `uv run python -m scripts.tool_docs`"
    )


def test_readme_markers_are_required() -> None:
    with pytest.raises(ValueError, match="markers"):
        updated_readme("no markers", "table")


def test_smoke_passes_on_the_real_server() -> None:
    assert smoke([sys.executable, "-m", "bluesky_mcp"])


def test_smoke_fails_on_stray_stdout() -> None:
    noisy = [sys.executable, "-c", "print('hello', flush=True); import sys; sys.stdin.read()"]
    with pytest.raises(SmokeError, match="not JSON-RPC"):
        smoke(noisy)


def test_smoke_fails_on_crash() -> None:
    with pytest.raises(SmokeError, match=r"closed stdout .*exit code 3"):
        smoke([sys.executable, "-c", "import sys; sys.exit(3)"])


def test_smoke_does_not_hang_on_a_silent_server() -> None:
    with pytest.raises(SmokeError, match="no answer within 1 s"):
        smoke([sys.executable, "-c", "import sys; sys.stdin.read()"], timeout=1)
