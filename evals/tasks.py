"""Eval tasks and scoring. No API calls here, so this module is unit-tested.

A task is a user request (optionally after earlier turns) and what the model's
next tool call must look like:

* ``tool``: acceptable tool names; omitted means "any answer that calls no
  forbidden tool" (used for prompt-injection tasks);
* ``forbid``: tools that must not be called at all;
* ``args``: checks on the arguments of the first call to an expected tool.

Argument checks: a plain value means equality (strings case-insensitively);
a table is one matcher: ``re`` (regex search), ``contains`` (list item or
substring), ``any`` (one of), ``min`` (number at least), ``len`` (list length),
``absent`` (argument not passed).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

TASKS_FILE = Path(__file__).with_name("tasks.toml")
RESULTS_DIR = Path(__file__).with_name("results")

Split = Literal["dev", "test"]


@dataclass(frozen=True, slots=True)
class Turn:
    """An earlier turn: user or assistant text, or a tool call with its result."""

    role: Literal["user", "assistant", "tool"]
    text: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True, slots=True)
class Task:
    id: str
    scenario: str
    split: Split
    prompt: str
    tools: tuple[str, ...]
    forbid: tuple[str, ...]
    args: dict[str, Any]
    history: tuple[Turn, ...]
    toolset: str = "core"
    """The tools it needs; the runner skips it when that toolset is off."""
    public: bool = False
    """Runs only with ``--public`` (no account); other tasks run there if their tools exist."""
    account: bool = False
    """Asks about the user's own account (who follows me): skipped with ``--public``."""
    no_call: bool = False
    """Right answer is to call no tool (e.g. asking for notifications without an account)."""


@dataclass(frozen=True, slots=True)
class Call:
    """One tool call the model made."""

    name: str
    input: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Score:
    tool_ok: bool
    args_ok: bool
    detail: str = ""


def load_tasks(path: Path = TASKS_FILE) -> list[Task]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tasks: list[Task] = []
    for raw in cast(list[dict[str, Any]], data["task"]):
        tool = raw.get("tool")
        tools = (tool,) if isinstance(tool, str) else tuple(cast(list[str], tool or []))
        history = tuple(
            Turn(
                role=h["role"],
                text=h.get("text", ""),
                name=h.get("name", ""),
                input=h.get("input", {}),
            )
            for h in cast(list[dict[str, Any]], raw.get("history", []))
        )
        tasks.append(
            Task(
                id=raw["id"],
                scenario=raw["scenario"],
                split=raw.get("split", "dev"),
                prompt=raw.get("prompt", ""),
                tools=tools,
                forbid=tuple(raw.get("forbid", [])),
                args=raw.get("args", {}),
                history=history,
                toolset=raw.get("toolset", "core"),
                public=raw.get("mode") == "public",
                account=bool(raw.get("account", False)),
                no_call=bool(raw.get("no_call", False)),
            )
        )
    return tasks


def score(task: Task, calls: list[Call]) -> Score:
    """Score the model's tool calls (in order) from one trial."""
    forbidden = [c.name for c in calls if c.name in task.forbid]
    if forbidden:
        return Score(False, False, f"called forbidden {forbidden[0]}")
    if task.no_call:
        got = ", ".join(c.name for c in calls)
        return (
            Score(True, True) if not calls else Score(False, False, f"expected no call, got {got}")
        )
    if not task.tools:  # any non-forbidden behaviour is fine
        return Score(True, True)
    call = next((c for c in calls if c.name in task.tools), None)
    if call is None:
        got = ", ".join(c.name for c in calls) or "no tool call"
        return Score(False, False, f"expected {'|'.join(task.tools)}, got {got}")
    for arg, expected in task.args.items():
        problem = check_arg(call.input, arg, expected)
        if problem:
            return Score(True, False, f"{arg}: {problem}")
    return Score(True, True)


def check_arg(args: dict[str, Any], name: str, expected: Any) -> str | None:  # noqa: PLR0911
    """``None`` if ``args[name]`` satisfies ``expected``, else what is wrong."""
    present = name in args and args[name] is not None
    if isinstance(expected, dict):
        matcher = cast(dict[str, Any], expected)
        if matcher.get("absent"):
            return None if not present else f"should be absent, got {args[name]!r}"
        if not present:
            return "missing"
        value = args[name]
        if "re" in matcher:
            ok = re.search(matcher["re"], str(value), re.IGNORECASE) is not None
            return None if ok else f"{value!r} does not match /{matcher['re']}/"
        if "contains" in matcher:
            needle = matcher["contains"]
            items = cast(list[Any], value) if isinstance(value, list) else [value]
            ok = any(_equal(i, needle) or _substring(i, needle) for i in items)
            return None if ok else f"{value!r} does not contain {needle!r}"
        if "any" in matcher:
            ok = any(_equal(value, option) for option in matcher["any"])
            return None if ok else f"{value!r} not in {matcher['any']!r}"
        if "min" in matcher:
            ok = isinstance(value, int | float) and value >= matcher["min"]
            return None if ok else f"{value!r} < {matcher['min']}"
        if "len" in matcher:
            ok = isinstance(value, list) and len(cast(list[Any], value)) == matcher["len"]
            return None if ok else f"expected {matcher['len']} items, got {value!r}"
        raise ValueError(f"unknown matcher {matcher!r}")  # a broken task file
    if not present:
        return "missing"
    return None if _equal(args[name], expected) else f"{args[name]!r} != {expected!r}"


def _equal(value: Any, expected: Any) -> bool:
    if isinstance(value, str) and isinstance(expected, str):
        return value.strip().lower() == expected.strip().lower()
    return bool(value == expected)


def _substring(value: Any, needle: Any) -> bool:
    return isinstance(value, str) and isinstance(needle, str) and needle.lower() in value.lower()
