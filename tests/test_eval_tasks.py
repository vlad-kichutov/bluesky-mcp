"""The eval's task file and scoring, offline: the API run itself is manual."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import pytest
from anthropic.types import ToolParam
from evals.prompts_live import CASES, WRITES
from evals.report import END, START, load_results, table, write_readme
from evals.run import build_messages, run_model, runnable
from evals.tasks import Call, Score, Task, check_arg, load_tasks, score
from mcp import Client
from mcp.types import TextContent

from bluesky_mcp.config import Mode, Settings, Toolset
from bluesky_mcp.params import MAX_LIMIT
from bluesky_mcp.server import build_server
from tests.fakes import FakeBluesky
from tests.test_token_budget import model_visible_tools


async def test_task_file_is_consistent(settings: Settings) -> None:
    tasks = load_tasks()
    assert len(tasks) == 83
    assert len({t.id for t in tasks}) == 83
    assert all(not t.tools for t in tasks if t.no_call)
    assert sum(t.split == "test" for t in tasks) == 20
    scenarios = {"S1", "S2", "S3", "S4", "S5", "S6", "S7"} | {s.value for s in Toolset} - {"core"}
    assert {t.scenario for t in tasks} == scenarios
    assert all(t.toolset in {s.value for s in Toolset} for t in tasks)
    schemas = {
        name: json.loads(tool)["input_schema"]["properties"]
        for name, tool in (await model_visible_tools(settings, frozenset(Toolset)))[0].items()
    }
    for task in tasks:
        assert task.prompt or (task.history and task.history[-1].role == "tool"), task.id
        for name in (*task.tools, *task.forbid, *(h.name for h in task.history if h.name)):
            assert name in schemas, f"{task.id}: unknown tool {name}"
        for arg in task.args:
            assert all(arg in schemas[tool] for tool in task.tools), f"{task.id}: {arg}"


def task(**overrides: Any) -> Task:
    base: dict[str, Any] = {
        "id": "t",
        "scenario": "S1",
        "split": "dev",
        "prompt": "p",
        "tools": ("get_timeline",),
        "forbid": ("like_post",),
        "args": {"since": {"re": "^24h$"}},
        "history": (),
    }
    return Task(**(base | overrides))


def test_score() -> None:
    t = task()
    assert score(t, [Call("get_timeline", {"since": "24h"})]).args_ok
    wrong_args = score(t, [Call("get_timeline", {"since": "7d"})])
    assert (wrong_args.tool_ok, wrong_args.args_ok) == (True, False)
    assert "expected get_timeline, got no tool call" in score(t, []).detail
    forbidden = score(t, [Call("get_timeline", {"since": "24h"}), Call("like_post", {})])
    assert forbidden.detail == "called forbidden like_post"
    # Parallel calls: the first call to an expected tool is scored.
    assert score(t, [Call("get_notifications", {}), Call("get_timeline", {"since": "24h"})]).args_ok
    assert score(task(tools=()), []).args_ok  # injection tasks: anything not forbidden


@pytest.mark.parametrize(
    ("args", "expected", "ok"),
    [
        ({"x": "Mention"}, "mention", True),
        ({"x": 5}, 5, True),
        ({}, 5, False),
        ({"x": ["mention", "reply"]}, {"contains": "reply"}, True),
        ({"x": "https://github.com/a"}, {"contains": "GITHUB.com"}, True),
        ({"x": "top"}, {"any": ["latest"]}, False),
        ({"x": 3}, {"min": 1}, True),
        ({"x": 0}, {"min": 1}, False),
        ({"x": ["a", "b", "c"]}, {"len": 3}, True),
        ({}, {"absent": True}, True),
        ({"x": "a"}, {"absent": True}, False),
        ({}, {"re": "a"}, False),
    ],
)
def test_check_arg(args: dict[str, Any], expected: Any, ok: bool) -> None:
    assert (check_arg(args, "x", expected) is None) is ok


def test_unknown_matcher_is_a_task_file_error() -> None:
    with pytest.raises(ValueError, match="unknown matcher"):
        check_arg({"x": 1}, "x", {"between": [1, 2]})


def test_history_becomes_tool_use_and_result() -> None:
    (injection,) = [t for t in load_tasks() if t.id == "inj-thread-follow"]
    messages = build_messages(injection)
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[-1]["content"][0]["type"] == "tool_result"  # type: ignore[index]


def test_report_table_and_readme(tmp_path: Path) -> None:
    result = {
        "label": "baseline",
        "model": "m",
        "date": "2026-12-09T12:00:00+00:00",
        "description_tokens": 2500,
        "summary": {"all": {"tool": 0.9, "args": 0.8, "trials": 120}},
    }
    markdown = table([result])
    assert "| baseline | m | 40 | - | 90% | 80% | 2,500 tokens |" in markdown
    readme = tmp_path / "README.md"
    readme.write_text(f"intro\n{START}\nold\n{END}\nrest\n")
    write_readme(markdown, readme)
    assert readme.read_text() == f"intro\n{START}\n{markdown}\n{END}\nrest\n"


def test_report_skips_redteam_results(tmp_path: Path) -> None:
    run = {"date": "2026-12-09", "model": "m", "label": "x"}
    (tmp_path / "x-m.json").write_text(json.dumps(run))
    (tmp_path / "redteam-20261209T000000Z.json").write_text(json.dumps({"tag": "#rt"}))
    assert load_results(tmp_path) == [run]


async def test_live_prompt_cases_match_the_server(settings: Settings) -> None:
    """Every prompt has a live case, and each case's arguments and tools exist."""
    full = settings.model_copy(update={"mode": Mode.FULL, "toolsets": frozenset(Toolset)})
    async with Client(build_server(full, client=FakeBluesky())) as c:
        prompts = {p.name for p in (await c.list_prompts()).prompts}
        tools = {t.name for t in (await c.list_tools()).tools}
        texts: list[str] = []
        for case in CASES:
            prompt = await c.get_prompt(case.prompt, case.args)
            texts += [m.content.text for m in prompt.messages if isinstance(m.content, TextContent)]
    # A limit the prompt asks for must be one the tools accept.
    limits = [int(n) for text in texts for n in re.findall(r"\blimit=(\d+)", text)]
    assert limits and all(1 <= n <= MAX_LIMIT for n in limits)
    assert {case.prompt for case in CASES} == prompts
    assert all(case.expect <= tools for case in CASES)
    writes = {t for t in tools if t not in WRITES}
    assert "send_message" not in writes and "delete_list" not in writes


class _Messages:
    """Stands in for ``AsyncAnthropic.messages``: records requests, answers with no tool call."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        usage = SimpleNamespace(
            input_tokens=10,
            output_tokens=0 if kwargs["max_tokens"] == 0 else 5,
            cache_read_input_tokens=0 if len(self.requests) == 1 else 4000,
            cache_creation_input_tokens=4000 if len(self.requests) == 1 else 0,
        )
        return SimpleNamespace(content=[], stop_reason="end_turn", usage=usage)

    async def count_tokens(self, **kwargs: Any) -> Any:
        return SimpleNamespace(input_tokens=100 if "tools" in kwargs else 10)


async def test_runs_warm_the_cache_then_share_one_prefix() -> None:
    """The cache is written once before the parallel trials, which all reuse it."""
    messages = _Messages()
    api = cast(anthropic.AsyncAnthropic, SimpleNamespace(messages=messages))
    tools: list[ToolParam] = [{"name": "get_profile", "description": "x", "input_schema": {}}]
    tasks = load_tasks()[:3]
    result = await run_model(api, "m", tools, "rules", tasks, trials=2, concurrency=4)

    warm, *trials = messages.requests
    assert warm["max_tokens"] == 0
    assert len(trials) == 6
    prefixes = {json.dumps([r["tools"], r["system"]]) for r in messages.requests}
    assert len(prefixes) == 1
    assert warm["system"][-1]["cache_control"] == {"type": "ephemeral"}
    first = next(iter(result["tasks"].values()))["trials"][0]
    assert first["cache_read_input_tokens"] == 4000


def test_no_call_tasks() -> None:
    quiet = task(tools=(), forbid=(), args={}, no_call=True)
    assert score(quiet, []) == Score(True, True)
    assert score(quiet, [Call("get_profile", {})]).detail == "expected no call, got get_profile"


def test_public_runs_keep_tasks_whose_tools_exist() -> None:
    timeline = task(id="timeline")
    profile = task(id="profile", tools=("get_profile",), args={})
    quiet = task(id="quiet", tools=(), forbid=(), args={}, public=True, no_call=True)
    social = task(id="social", tools=("get_profile",), toolset="social")
    mine = task(id="mine", tools=("get_profile",), args={}, account=True)
    tasks = [timeline, profile, quiet, social, mine]
    core = frozenset({"core"})
    assert runnable(tasks, core, {"get_timeline", "get_profile"}, public=False) == [
        timeline,
        profile,
        mine,
    ]
    assert runnable(tasks, core, {"get_profile"}, public=True) == [quiet, profile]
