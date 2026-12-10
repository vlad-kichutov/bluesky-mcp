"""Generate the README tool and prompt tables from the server itself.

    uv run python -m scripts.tool_docs          # rewrite README.md
    uv run python -m scripts.tool_docs --check  # exit 1 if README.md is stale

A test runs the check, so the README cannot drift from the code.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, cast

from mcp import Client
from mcp.types import Prompt, Tool

from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.config import Mode, Toolset, load_settings
from bluesky_mcp.server import build_server

README = Path(__file__).resolve().parents[1] / "README.md"
START, END = "<!-- tools:start -->", "<!-- tools:end -->"
MODES = (Mode.READ_ONLY, Mode.WRITE, Mode.FULL)
_ENV = {"BLUESKY_HANDLE": "docs.bsky.social", "BLUESKY_APP_PASSWORD": "abcd-efgh-ijkl-mnop"}


class _NoBluesky:
    """Listing needs no network; any Bluesky call is a bug."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"docs generation tried to call Bluesky ({name})")


async def _listing(
    mode: Mode, toolsets: frozenset[Toolset] = frozenset(Toolset)
) -> tuple[list[Tool], list[Prompt]]:
    settings = load_settings(_ENV).model_copy(update={"mode": mode, "toolsets": toolsets})
    server = build_server(settings, client=cast(BlueskyClient, _NoBluesky()))
    async with Client(server) as client:
        return (await client.list_tools()).tools, (await client.list_prompts()).prompts


def _first_mode(names_by_mode: dict[Mode, set[str]], name: str) -> str:
    return next(m.value for m in MODES if name in names_by_mode[m])


async def _toolset_of() -> tuple[dict[str, Toolset], dict[str, Toolset]]:
    """The toolset each tool and prompt belongs to: core first, then the one adding it."""
    tools: dict[str, Toolset] = {}
    prompts: dict[str, Toolset] = {}
    for toolset in Toolset:
        listed_tools, listed_prompts = await _listing(Mode.FULL, frozenset({Toolset.CORE, toolset}))
        for tool in listed_tools:
            tools.setdefault(tool.name, toolset)
        for prompt in listed_prompts:
            prompts.setdefault(prompt.name, toolset)
    return tools, prompts


def _cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


async def render() -> str:
    """The Markdown that goes between the markers."""
    listings = {mode: await _listing(mode) for mode in MODES}
    tool_modes = {m: {t.name for t in listings[m][0]} for m in MODES}
    prompt_modes = {m: {p.name for p in listings[m][1]} for m in MODES}
    tools, prompts = listings[Mode.FULL]
    toolsets, prompt_toolsets = await _toolset_of()

    lines = [
        "| Tool | Toolset | Lowest mode | Kind | What it does |",
        "|---|---|---|---|---|",
    ]
    for tool in tools:
        hints = tool.annotations
        kind = (
            "read"
            if hints and hints.read_only_hint
            else "destructive"
            if hints and hints.destructive_hint
            else "write"
        )
        mode = _first_mode(tool_modes, tool.name)
        toolset = toolsets[tool.name].value
        lines.append(
            f"| `{tool.name}` | `{toolset}` | `{mode}` | {kind} | {_cell(tool.description)} |"
        )
    lines += ["", "| Prompt | Toolset | Lowest mode | What it does |", "|---|---|---|---|"]
    for prompt in prompts:
        args = ", ".join(a.name for a in prompt.arguments or [])
        mode = _first_mode(prompt_modes, prompt.name)
        toolset = prompt_toolsets[prompt.name].value
        lines.append(
            f"| `{prompt.name}({args})` | `{toolset}` | `{mode}` | {_cell(prompt.description)} |"
        )
    return "\n".join(lines)


def updated_readme(text: str, table: str) -> str:
    """``text`` with the block between the markers replaced by ``table``."""
    head, sep, rest = text.partition(START)
    _, sep2, tail = rest.partition(END)
    if not sep or not sep2:
        raise ValueError(f"README.md needs the markers {START} and {END}")
    return f"{head}{START}\n{table}\n{END}{tail}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the README tool tables.")
    parser.add_argument("--check", action="store_true", help="fail if README.md is stale")
    args = parser.parse_args()
    current = README.read_text()
    new = updated_readme(current, asyncio.run(render()))
    if args.check:
        if new != current:
            sys.exit("README.md tool tables are stale: run `uv run python -m scripts.tool_docs`")
        return
    README.write_text(new)
    print("README.md tool tables updated")


if __name__ == "__main__":
    main()
