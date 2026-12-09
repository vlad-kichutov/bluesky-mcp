"""Tracing: span tree and attributes, and how the exporter is switched on."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from typing import Any

import mcp.shared._otel
import pytest
from atproto.exceptions import BadRequestError
from mcp import Client
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

import bluesky_mcp.bluesky
from bluesky_mcp import telemetry
from bluesky_mcp.bluesky import NotFoundError
from bluesky_mcp.config import Settings
from bluesky_mcp.server import build_server
from tests.conftest import FAKE_PASSWORD
from tests.test_bluesky import Harness, profile_view, rate_limited, xrpc_error


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """Route the SDK's and our tracer to an in-memory exporter for one test."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(bluesky_mcp.bluesky, "_tracer", provider.get_tracer("bluesky_mcp"))
    monkeypatch.setattr(mcp.shared._otel, "_tracer", provider.get_tracer("mcp"))
    yield exporter
    provider.shutdown()


def by_name(exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    return {span.name: span for span in exporter.get_finished_spans()}


def span_id(span: ReadableSpan) -> int:
    assert span.context is not None
    return span.context.span_id


def parent_of(span: ReadableSpan) -> int | None:
    return span.parent.span_id if span.parent else None


def all_attribute_values(exporter: InMemorySpanExporter) -> list[Any]:
    values: list[Any] = []
    for span in exporter.get_finished_spans():
        values.extend((span.attributes or {}).values())
        for event in span.events:
            values.extend((event.attributes or {}).values())
    return values


async def test_tool_call_span_has_bluesky_child_spans(
    settings: Settings, spans: InMemorySpanExporter
) -> None:
    h = Harness([profile_view()])
    server = build_server(settings, client=h.client)
    async with Client(server) as c:
        result = await c.call_tool(
            "get_profile", {"actor": "alice.bsky.social", "include_posts": 0}
        )
    assert not result.is_error
    named = by_name(spans)
    tool = named["tools/call get_profile"]
    call = named["bluesky get_profile"]
    login = named["bluesky login"]
    assert call.kind is SpanKind.CLIENT
    assert parent_of(call) == span_id(tool)
    assert parent_of(login) == span_id(call)
    assert call.attributes == {
        "bluesky.operation": "get_profile",
        "bluesky.write": False,
        "bluesky.attempts": 1,
    }
    # No arguments, handles or secrets in any span.
    for value in all_attribute_values(spans):
        assert "alice" not in str(value)
        assert FAKE_PASSWORD not in str(value)


async def test_retries_and_errors_are_recorded(spans: InMemorySpanExporter) -> None:
    h = Harness([rate_limited(1), xrpc_error(BadRequestError, 400, "NotFound", "Profile gone")])
    with pytest.raises(NotFoundError):
        await h.client.get_profile("alice.bsky.social")
    call = by_name(spans)["bluesky get_profile"]
    assert call.attributes is not None
    assert call.attributes["bluesky.attempts"] == 2
    assert call.attributes["error.type"] == "NotFoundError"
    assert call.status.status_code is StatusCode.ERROR
    assert call.status.description is None  # messages may quote content; only the type
    assert [e.name for e in call.events] == ["rate_limited"]


# --- configure_tracing ------------------------------------------------------------------


def test_tracing_is_off_without_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[object] = []
    monkeypatch.setattr("opentelemetry.trace.set_tracer_provider", installed.append)
    assert telemetry.configure_tracing({}) is telemetry.noop
    endpoint = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}
    disabled = {**endpoint, "OTEL_SDK_DISABLED": "true"}
    assert telemetry.configure_tracing(disabled) is telemetry.noop
    assert installed == []


def test_tracing_installs_an_otlp_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[TracerProvider] = []
    monkeypatch.setattr("opentelemetry.trace.set_tracer_provider", installed.append)
    stop = telemetry.configure_tracing(
        {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://localhost:4318/v1/traces"}
    )
    (provider,) = installed
    assert provider.resource.attributes["service.name"] == "bluesky-mcp"
    stop()  # flushes nothing: no spans were created


def test_missing_extra_is_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(sys.modules, "opentelemetry.sdk.trace", None)
    with caplog.at_level(logging.WARNING, logger="bluesky_mcp.telemetry"):
        stop = telemetry.configure_tracing({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://x:4318"})
    assert stop is telemetry.noop
    assert "bluesky-mcp[otel]" in caplog.text


def test_tracing_log_hides_endpoint_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    installed: list[TracerProvider] = []
    monkeypatch.setattr("opentelemetry.trace.set_tracer_provider", installed.append)
    endpoint = "https://user:s3cr3t@otlp.example.com:4318/v1/traces?api-key=k3y"
    with caplog.at_level(logging.INFO, logger="bluesky_mcp.telemetry"):
        stop = telemetry.configure_tracing({"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint})
    stop()
    (record,) = [r for r in caplog.records if r.getMessage() == "tracing enabled"]
    assert record.__dict__["otlp_endpoint"] == "https://otlp.example.com:4318"
