"""Optional OpenTelemetry tracing, enabled by the standard ``OTEL_*`` variables.

The MCP SDK already opens a span for every request (``tools/call get_timeline``,
with the OTel GenAI attributes), and the Bluesky client adds a child span per API
call. Without an SDK and exporter those spans are no-ops. This module installs
both when the ``otel`` extra is present and an OTLP endpoint is configured:

    pip install 'bluesky-mcp[otel]'
    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 bluesky-mcp

Spans never carry post text, handles or secrets (see ``bluesky._call``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

from bluesky_mcp import __version__

logger = logging.getLogger(__name__)

ENDPOINT_VARS = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")

Shutdown = Callable[[], None]


def noop() -> None:
    return None


def _origin(url: str) -> str:
    """scheme://host:port only: the URL may carry credentials (user:pass@, ?api-key=)."""
    parts = urlsplit(url)
    host = parts.hostname or "?"
    return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")


def configure_tracing(environ: Mapping[str, str]) -> Shutdown:
    """Install an OTLP/HTTP trace exporter if configured; return a flush-and-stop hook."""
    if environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        return noop
    endpoint = next((environ[v] for v in ENDPOINT_VARS if environ.get(v, "").strip()), None)
    if endpoint is None:
        return noop
    try:
        from opentelemetry import trace  # noqa: PLC0415 - optional extra
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
        from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: PLC0415
    except ImportError:
        logger.warning(
            "OTLP endpoint is set but tracing is not installed; "
            "install 'bluesky-mcp[otel]' to export traces"
        )
        return noop

    # Resource.create() reads OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES on top.
    resource = Resource.create({"service.name": "bluesky-mcp", "service.version": __version__})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    logger.info("tracing enabled", extra={"otlp_endpoint": _origin(endpoint)})
    return provider.shutdown
