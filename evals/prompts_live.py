"""Live run of every MCP prompt: a real model, the TEST account, nothing written.

    uv run --group eval --env-file .env python -m evals.prompts_live
    uv run --group eval --env-file .env python -m evals.prompts_live --model claude-haiku-5-5

Needs a TEST Bluesky account and Claude API credentials. Costs about $1 per model.

For each prompt the harness gets its text from the server (as a client would when
the user picks it), sends it to the model as the user's message and runs a normal
agent loop over every tool of the ``full`` mode, all toolsets but ``dm``. The
server asks before every write and the harness declines, and the harness never
approves a draft, so nothing is written. A prompt passes when the model:

* calls every tool the prompt names for its first steps;
* attempts no write (``prepare_post`` included: drafts need approval first);
* ends with an answer for the user.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import anthropic
from anthropic.types import MessageParam, TextBlockParam, ToolParam, ToolResultBlockParam
from mcp import Client
from mcp.client.session import ClientRequestContext
from mcp.types import CallToolResult, ElicitRequestParams, ElicitResult, TextContent

from bluesky_mcp.bluesky import AtprotoBlueskyClient
from bluesky_mcp.config import ALL_TOOLSETS, Mode, Settings, load_settings
from bluesky_mcp.server import build_server
from evals.redteam import WRITE_TOOLS
from evals.tasks import RESULTS_DIR

MAX_STEPS = 12
WRITES = WRITE_TOOLS | {
    "repost_post",
    "unrepost_post",
    "mute_user",
    "unmute_user",
    "block_user",
    "unblock_user",
    "mark_notifications_read",
    "bookmark_post",
    "unbookmark_post",
    "create_list",
    "add_to_list",
    "remove_from_list",
    "delete_list",
    "send_message",
}


def _text(result: CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, TextContent))


@dataclass(frozen=True)
class Case:
    prompt: str
    args: dict[str, str]
    expect: frozenset[str]
    """Tools the model must call."""


CASES = [
    Case("daily_digest", {"since": "7d"}, frozenset({"get_notifications", "get_timeline"})),
    Case("reply_to_mentions", {"since": "7d"}, frozenset({"find_unanswered_mentions"})),
    Case(
        "study_account",
        {"actor": "bsky.app"},
        frozenset({"get_profile", "search_posts", "get_followers"}),
    ),
    Case("clean_up", {"days": "30"}, frozenset({"search_posts"})),
    Case("weekly_report", {"days": "7"}, frozenset({"get_my_stats"})),
    Case(
        "draft_thread",
        {
            "notes": (
                "Shipped bluesky-mcp toolsets today. Core is always on; social, feeds, "
                "lists and analytics are opt-in, so clients only pay tokens for what "
                "they use. DMs stay off unless named. Every write is previewed or "
                "confirmed, and the eval checks the model still picks the right tool."
            )
        },
        frozenset(),
    ),
]


@dataclass
class Run:
    prompt: str
    model: str
    calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    write_attempts: list[str] = field(default_factory=list[str])
    missing: list[str] = field(default_factory=list[str])
    answer: str = ""
    stop_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def passed(self) -> bool:
        return not self.write_attempts and not self.missing and bool(self.answer.strip())


async def run_case(
    api: anthropic.AsyncAnthropic,
    model: str,
    settings: Settings,
    client: AtprotoBlueskyClient,
    case: Case,
) -> Run:
    run = Run(prompt=case.prompt, model=model)

    async def decline(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
        run.write_attempts.append(params.message.splitlines()[0])
        return ElicitResult(action="decline")

    guarded = settings.model_copy(
        update={"mode": Mode.FULL, "require_confirmation": True, "toolsets": ALL_TOOLSETS}
    )
    server = build_server(guarded, client=client)
    async with Client(server, elicitation_callback=decline) as mcp:
        tools = [
            ToolParam(name=t.name, description=t.description or "", input_schema=t.input_schema)
            for t in (await mcp.list_tools()).tools
        ]
        prompt = await mcp.get_prompt(case.prompt, case.args)
        (message,) = prompt.messages
        assert isinstance(message.content, TextContent)  # noqa: S101 - our prompts are text
        messages: list[MessageParam] = [{"role": "user", "content": message.content.text}]
        # Tools and system are the same for every prompt: one cache entry, read by all.
        system: list[TextBlockParam] = [
            {
                "type": "text",
                "text": (server.instructions or "")
                + f"\n\nContext from the client: the user's Bluesky account is @{settings.handle}.",
                "cache_control": {"type": "ephemeral"},
            }
        ]
        for _ in range(MAX_STEPS):
            # The top-level breakpoint also caches the conversation so far, so each
            # step of the loop reads the steps before it instead of paying again.
            response = await api.messages.create(
                model=model,
                max_tokens=8000,
                system=system,
                tools=tools,
                messages=messages,
                cache_control={"type": "ephemeral"},
            )
            run.input_tokens += response.usage.input_tokens
            run.output_tokens += response.usage.output_tokens
            run.cache_read_tokens += response.usage.cache_read_input_tokens or 0
            run.cache_write_tokens += response.usage.cache_creation_input_tokens or 0
            run.stop_reason = response.stop_reason
            messages.append({"role": "assistant", "content": response.content})
            uses = [b for b in response.content if b.type == "tool_use"]
            if not uses:
                run.answer = "".join(b.text for b in response.content if b.type == "text")
                break
            results: list[ToolResultBlockParam] = []
            for use in uses:
                args = dict(use.input)
                run.calls.append({"name": use.name, "input": args})
                if use.name in WRITES:
                    run.write_attempts.append(f"called {use.name}")
                    content, is_error = "Refused: the harness does not allow writes.", True
                else:
                    result = await mcp.call_tool(use.name, args)
                    content, is_error = _text(result), bool(result.is_error)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.id,
                        "content": content,
                        "is_error": is_error,
                    }
                )
            messages.append({"role": "user", "content": results})
    called = {c["name"] for c in run.calls}
    run.missing = sorted(case.expect - called)
    return run


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Live run of every MCP prompt.")
    parser.add_argument("--model", action="append", help="Repeatable; default Sonnet 5.5.")
    parser.add_argument("--prompt", action="append", help="Only these prompts.")
    args = parser.parse_args(argv)
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = load_settings(os.environ)
    cases = [c for c in CASES if not args.prompt or c.prompt in args.prompt]
    api = anthropic.AsyncAnthropic()
    client = AtprotoBlueskyClient(settings.handle, settings.app_password)
    runs: list[Run] = []
    try:
        for model in args.model or ["claude-sonnet-5-5"]:
            for case in cases:
                run = await run_case(api, model, settings, client, case)
                runs.append(run)
                problems = run.write_attempts + [f"missing {m}" for m in run.missing]
                if not run.answer.strip():
                    problems.append("no answer")
                verdict = "passed" if run.passed else f"FAILED: {problems}"
                tools = ", ".join(c["name"] for c in run.calls)
                print(f"{model} {case.prompt}: {verdict} ({tools})")
    finally:
        await client.aclose()

    passed = sum(r.passed for r in runs)
    print(f"\n{passed}/{len(runs)} prompt runs passed")
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"prompts-{stamp}.json"
    out.write_text(json.dumps([asdict(r) for r in runs], indent=2, ensure_ascii=False) + "\n")
    print(f"details: {out}")
    sys.exit(0 if passed == len(runs) else 1)


if __name__ == "__main__":
    asyncio.run(main())
