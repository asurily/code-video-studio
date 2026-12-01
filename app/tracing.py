from __future__ import annotations

import os
from typing import Any

from opentelemetry import context, propagate, trace
from opentelemetry.trace import Status, StatusCode


def configure_tracing() -> bool:
    endpoint = os.environ.get("CVS_OTEL_ENDPOINT", "").strip()
    if not endpoint:
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError:
        return False
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return True
    ratio = max(0.0, min(1.0, float(os.environ.get("CVS_OTEL_SAMPLE_RATIO", "1"))))
    provider = TracerProvider(
        resource=Resource.create({"service.name": os.environ.get("CVS_SERVICE_NAME", "code-video-studio")}),
        sampler=ParentBased(TraceIdRatioBased(ratio)),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    return True


tracing_enabled = configure_tracing()
tracer = trace.get_tracer("code-video-studio")


def inject_traceparent() -> str | None:
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier.get("traceparent")


def extracted_context(traceparent: str | None) -> context.Context:
    return propagate.extract({"traceparent": traceparent} if traceparent else {})


def record_error(span: Any, exc: Exception) -> None:
    span.record_exception(exc)
    span.set_status(Status(StatusCode.ERROR, str(exc)))
