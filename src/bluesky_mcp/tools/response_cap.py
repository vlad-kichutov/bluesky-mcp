"""Cap on the size of a whole read result.

Each untrusted field is capped where it is cleaned, but fifty posts with long alt
texts still add up. A read result over the cap loses items from the end of its
longest list until it fits, and says so in its text: the model sees "showing N of
M", never a silently short list.

The cap applies per call: ``BlueskyMCPServer.call_tool`` sets it from settings.
Write results (previews, published posts) are never cut: the user must see
exactly what will be or was written.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any, TypeVar, cast

from pydantic import BaseModel

logger = logging.getLogger(__name__)

DEFAULT_CAP_KB = 48
RESPONSE_CAP: ContextVar[int] = ContextVar("response_cap", default=DEFAULT_CAP_KB * 1024)
"""Bytes of text plus structured content one result may take."""

TRIMMABLE = frozenset(
    {
        "items",
        "members",
        "members_sample",
        "accounts",
        "posts",
        "recent_posts",
        "replies",
        "to_answer",
        "new_followers",
        "timeline_highlights",
        "top_posts",
        "feeds",
    }
)
"""List fields that can lose items from the end. Never ``parents`` (a thread's
context), ``parts`` (a draft) or per-post fields such as alt texts and facets."""

M = TypeVar("M", bound=BaseModel)


def size_of(text: str, structured: dict[str, Any]) -> int:
    return len(text.encode()) + len(json.dumps(structured, ensure_ascii=False).encode())


def _lists(node: object) -> Iterator[list[object]]:
    """Every trimmable list in a dumped model, depth first."""
    if isinstance(node, dict):
        for key, value in cast(dict[str, object], node).items():
            if key in TRIMMABLE and isinstance(value, list):
                found = cast(list[object], value)
                yield found
                yield from _lists(found)
            else:
                yield from _lists(value)
    elif isinstance(node, list):
        items = cast(list[object], node)
        for value in items:
            yield from _lists(value)


def _longest(data: object) -> list[object] | None:
    """The longest non-empty trimmable list anywhere in ``data``."""
    return max((lst for lst in _lists(data) if lst), key=len, default=None)


def _count(data: object) -> int:
    return sum(len(lst) for lst in _lists(data))


def fit(model: M, render: Callable[[M], str], cap: int) -> tuple[M, str]:
    """``model`` cut to fit ``cap`` bytes, and its text with a note if it was cut."""
    text = render(model)
    size = size_of(text, model.model_dump(mode="json", exclude_none=True))
    if size <= cap:
        return model, text
    data = model.model_dump()
    total = _count(data)
    while size > cap:
        longest = _longest(data)
        if longest is None:  # nothing left to cut: every field is capped on its own
            logger.warning("result over the size cap", extra={"bytes": size, "cap": cap})
            break
        # Cut in proportion to the overshoot, at least one item per round.
        keep = min(len(longest) - 1, int(len(longest) * cap / size * 0.9))
        del longest[max(keep, 0) :]
        if "next_cursor" in data:
            # The API cursor points past every item of the page: keeping it would
            # skip the dropped items. The note says how to get them instead.
            data["next_cursor"] = None
        model = type(model).model_validate(data)
        text = render(model)
        size = size_of(text, model.model_dump(mode="json", exclude_none=True))
    kept = _count(data)
    return model, text + (
        f"\n\n[Cut to fit {cap // 1024} KB: showing {kept} of {total} items. "
        "Ask for fewer at a time (a lower limit) or a narrower request to see the rest.]"
    )
