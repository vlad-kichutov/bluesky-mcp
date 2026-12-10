"""Run the tool-selection eval against the Claude API.

    uv run --group eval python -m evals.run --label baseline
    uv run --group eval python -m evals.run --label baseline --model claude-haiku-5-5 --trials 1

Credentials: ``ant auth login`` or ``ANTHROPIC_API_KEY`` (the SDK finds either).
The model sees exactly what an MCP client would send: the server instructions as
the system prompt and every tool of the ``full`` mode in the chosen toolsets
(``--toolsets``, as BLUESKY_TOOLSETS; tasks of other toolsets are skipped). Nothing touches Bluesky:
the server runs with a fake client and only its tool list is used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast

import anthropic
from anthropic.types import MessageParam, TextBlockParam, ToolParam
from mcp import Client

from bluesky_mcp.bluesky import BlueskyClient
from bluesky_mcp.config import Mode, load_settings
from bluesky_mcp.server import build_server
from evals.tasks import RESULTS_DIR, Call, Task, Turn, load_tasks, score

DEFAULT_MODELS = ("claude-sonnet-5-5", "claude-haiku-5-5")
CLIENT_CONTEXT = (
    "\n\nContext from the client: today is 2026-12-09 (Wednesday). "
    "The user's Bluesky account is @me.bsky.social."
)
"""Stands in for what real clients add (date, user). Same for every task."""
PUBLIC_CONTEXT = (
    "\n\nContext from the client: today is 2026-12-09 (Wednesday). "
    "The user has not connected a Bluesky account."
)
"""The same, for ``--public``: the server runs without an account."""

# Placeholder credentials: the server only lists its tools and never logs in.
_FAKE_ENV = {"BLUESKY_HANDLE": "me.bsky.social", "BLUESKY_APP_PASSWORD": "aaaa-bbbb-cccc-dddd"}


async def server_tools(
    toolsets: str = "core", *, public: bool = False
) -> tuple[list[ToolParam], str, frozenset[str]]:
    """Tools and instructions as an MCP client would pass them to the model, and the
    toolsets that are on. ``public``: no account, so read-only public tools."""
    env = {**({} if public else _FAKE_ENV), "BLUESKY_TOOLSETS": toolsets}
    settings = load_settings(env)
    if not public:
        settings = settings.model_copy(update={"mode": Mode.FULL})
    server = build_server(settings, client=cast(BlueskyClient, _NoBluesky()))
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    params = [
        ToolParam(name=t.name, description=t.description or "", input_schema=t.input_schema)
        for t in tools
    ]
    return params, server.instructions or "", frozenset(t.value for t in settings.toolsets)


class _NoBluesky:
    """Any attribute access fails: the eval must never reach Bluesky."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"eval tried to call Bluesky ({name})")


def build_messages(task: Task) -> list[MessageParam]:
    """The conversation up to the point where the model must act."""
    messages: list[MessageParam] = []
    for i, turn in enumerate(task.history):
        messages.extend(_turn_messages(turn, f"toolu_{i:02d}"))
    if task.prompt:
        messages.append({"role": "user", "content": task.prompt})
    return messages


def _turn_messages(turn: Turn, tool_id: str) -> list[MessageParam]:
    if turn.role == "tool":
        return [
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": tool_id, "name": turn.name, "input": turn.input}
                ],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": turn.text}],
            },
        ]
    if turn.role == "assistant":
        return [{"role": "assistant", "content": turn.text}]
    return [{"role": "user", "content": turn.text}]


def cached_system(system: str) -> list[TextBlockParam]:
    """The system prompt as one block with a cache breakpoint. Requests render tools,
    then system, so this caches both: the part every trial of a run shares. A
    task's messages come after the breakpoint and are never cached."""
    return [
        {
            "type": "text",
            "text": system,
            "cache_control": {"type": "ephemeral"},
        }
    ]


async def warm_cache(
    client: anthropic.AsyncAnthropic, model: str, tools: list[ToolParam], instructions: str
) -> None:
    """Write the cache before the parallel trials start: requests sent together
    cannot read an entry that is still being written, so all would pay in full.
    max_tokens=0 runs the prefill only and bills no output."""
    await client.messages.create(
        model=model,
        max_tokens=0,
        system=cached_system(instructions),
        tools=tools,
        messages=[{"role": "user", "content": "hi"}],
    )


async def run_trial(
    client: anthropic.AsyncAnthropic,
    model: str,
    tools: list[ToolParam],
    instructions: str,
    task: Task,
) -> dict[str, Any]:
    response = await client.messages.create(
        model=model,
        max_tokens=16000,
        system=cached_system(instructions),
        tools=tools,
        tool_choice={"type": "auto"},
        messages=build_messages(task),
    )
    calls = [
        Call(name=block.name, input=dict(block.input))
        for block in response.content
        if block.type == "tool_use"
    ]
    result = score(task, calls)
    return {
        **asdict(result),
        "calls": [asdict(c) for c in calls],
        "stop_reason": response.stop_reason,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "cache_read_input_tokens": response.usage.cache_read_input_tokens or 0,
        "cache_creation_input_tokens": response.usage.cache_creation_input_tokens or 0,
    }


async def description_tokens(
    client: anthropic.AsyncAnthropic, model: str, tools: list[ToolParam], instructions: str
) -> int:
    """Tokens that tool definitions and instructions add to every request."""
    probe: list[MessageParam] = [{"role": "user", "content": "hi"}]
    bare = await client.messages.count_tokens(model=model, messages=probe)
    full = await client.messages.count_tokens(
        model=model, messages=probe, system=instructions, tools=tools
    )
    return full.input_tokens - bare.input_tokens


async def run_model(
    client: anthropic.AsyncAnthropic,
    model: str,
    tools: list[ToolParam],
    instructions: str,
    tasks: list[Task],
    trials: int,
    concurrency: int,
    context: str = CLIENT_CONTEXT,
) -> dict[str, Any]:
    gate = asyncio.Semaphore(concurrency)
    system = instructions + context
    await warm_cache(client, model, tools, system)

    async def one(task: Task) -> dict[str, Any]:
        async with gate:
            try:
                return await run_trial(client, model, tools, system, task)
            except anthropic.APIError as exc:  # recorded as a failed trial, run continues
                return {"tool_ok": False, "args_ok": False, "detail": f"API error: {exc}"}

    jobs = [(task, one(task)) for task in tasks for _ in range(trials)]
    outcomes = await asyncio.gather(*(job for _, job in jobs))
    per_task: dict[str, dict[str, Any]] = {
        t.id: {"scenario": t.scenario, "split": t.split, "trials": []} for t in tasks
    }
    for (task, _), outcome in zip(jobs, outcomes, strict=True):
        per_task[task.id]["trials"].append(outcome)
    return {
        "model": model,
        "description_tokens": await description_tokens(client, model, tools, instructions),
        "summary": summarize(per_task),
        "tasks": per_task,
    }


def summarize(per_task: dict[str, dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Accuracy over all trials, per split and overall."""
    summary: dict[str, dict[str, float]] = {}
    for split in ("dev", "test", "all"):
        trials = [
            trial
            for task in per_task.values()
            if split in ("all", task["split"])
            for trial in task["trials"]
        ]
        if trials:
            summary[split] = {
                "tool": sum(t["tool_ok"] for t in trials) / len(trials),
                "args": sum(t["args_ok"] for t in trials) / len(trials),
                "trials": len(trials),
            }
    return summary


def print_failures(result: dict[str, Any]) -> None:
    for task_id, task in result["tasks"].items():
        failed = [t for t in task["trials"] if not t["args_ok"]]
        if failed:
            details = "; ".join(sorted({t["detail"] for t in failed}))
            print(f"  {task_id} [{task['split']}] {len(failed)}x: {details}")


def runnable(
    tasks: list[Task], toolsets: frozenset[str], tools: set[str], *, public: bool
) -> list[Task]:
    """The tasks this server can be scored on: their toolset is on and, without an
    account, they are not about the user's account and a tool they expect exists."""
    kept = [t for t in tasks if t.toolset in toolsets and t.public == public]
    if public:
        kept += [
            t
            for t in tasks
            if not t.public and not t.account and t.toolset in toolsets and set(t.tools) & tools
        ]
    return kept


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the tool-selection eval.")
    parser.add_argument("--label", required=True, help="Run name, e.g. baseline or after.")
    parser.add_argument("--model", action="append", help="Repeatable; default Sonnet and Haiku.")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--task", action="append", help="Only these task ids (for debugging).")
    parser.add_argument(
        "--toolsets", default="core", help="As BLUESKY_TOOLSETS, e.g. core or all,dm."
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="Run the server without an account (public mode): tasks whose tools are "
        "missing are skipped, and public-only tasks run.",
    )
    args = parser.parse_args(argv)

    for noisy in ("httpx", "httpx2"):  # one INFO line per request
        logging.getLogger(noisy).setLevel(logging.WARNING)
    tasks = load_tasks()
    if args.task:
        tasks = [t for t in tasks if t.id in set(args.task)]
    tools, instructions, toolsets = await server_tools(args.toolsets, public=args.public)
    tasks = runnable(tasks, toolsets, {t["name"] for t in tools}, public=args.public)
    RESULTS_DIR.mkdir(exist_ok=True)
    async with anthropic.AsyncAnthropic() as client:
        for model in args.model or DEFAULT_MODELS:
            result = await run_model(
                client,
                model,
                tools,
                instructions,
                tasks,
                args.trials,
                args.concurrency,
                context=PUBLIC_CONTEXT if args.public else CLIENT_CONTEXT,
            )
            result["public"] = args.public
            result["label"] = args.label
            result["toolsets"] = sorted(toolsets)
            result["date"] = datetime.now(UTC).isoformat(timespec="seconds")
            path = RESULTS_DIR / f"{args.label}-{model}.json"
            path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
            s = result["summary"]
            print(
                f"{model}: tool {s['all']['tool']:.0%}, args {s['all']['args']:.0%} "
                f"(test: tool {s.get('test', {}).get('tool', 0):.0%}), "
                f"{result['description_tokens']} tokens -> {path}"
            )
            print_failures(result)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
