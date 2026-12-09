"""Leaner tool input schemas: what clients send to the model on every turn.

Pydantic's JSON schema for tool parameters carries noise that tells the model
nothing: a ``title`` per parameter that repeats its name, and optional
parameters spelled ``anyOf: [<type>, {"type": "null"}]`` with ``default: null``.
``compact_input_schema`` removes both; the eval measures the saving.

Only the published schema changes. Arguments are still validated by pydantic
against the full signature (an explicit ``null`` is accepted as before), and
every constraint (``maxLength``, ``pattern``, ``enum``, ranges) is kept.
"""

from __future__ import annotations

from typing import Any, cast

_NULL = {"type": "null"}


def compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``schema`` without auto-generated titles and nullable wrappers,
    in the parameters and in nested models (``$defs``)."""
    compact = _compact_object(schema)
    defs = cast(dict[str, dict[str, Any]], schema.get("$defs", {}))
    if defs:
        compact["$defs"] = {name: _compact_object(d) for name, d in defs.items()}
    return compact


def _compact_object(schema: dict[str, Any]) -> dict[str, Any]:
    compact = {k: v for k, v in schema.items() if k != "title"}
    properties = cast(dict[str, dict[str, Any]], schema.get("properties", {}))
    compact["properties"] = {name: _compact_property(p) for name, p in properties.items()}
    return compact


def _compact_property(prop: dict[str, Any]) -> dict[str, Any]:
    result = {k: v for k, v in prop.items() if k != "title"}
    variants = cast(list[dict[str, Any]], result.get("anyOf", []))
    if len(variants) == 2 and _NULL in variants and result.get("default", ...) is None:
        (inner,) = [v for v in variants if v != _NULL]
        del result["anyOf"], result["default"]
        result = {**inner, **result}
    return result
