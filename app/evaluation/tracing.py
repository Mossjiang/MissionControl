from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)

_LOCK = threading.Lock()
_PROVIDER: TracerProvider | None = None
_SPAN_LOG: Path | None = None


def _serialize(span) -> dict[str, Any]:
    context = span.get_span_context()
    parent = span.parent
    return {
        "name": span.name,
        "trace_id": format(context.trace_id, "032x"),
        "span_id": format(context.span_id, "016x"),
        "parent_span_id": format(parent.span_id, "016x") if parent else None,
        "start_time_ns": span.start_time,
        "end_time_ns": span.end_time,
        "duration_ms": (
            round((span.end_time - span.start_time) / 1e6, 3)
            if span.end_time
            else None
        ),
        "attributes": dict(span.attributes or {}),
        "events": [
            {
                "name": event.name,
                "attributes": dict(event.attributes or {}),
                "timestamp": event.timestamp,
            }
            for event in span.events
        ],
    }


class JsonlSpanExporter(SpanExporter):
    def __init__(self, path: Path) -> None:
        self.path = path

    def export(self, spans):
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                for span in spans:
                    handle.write(json.dumps(_serialize(span), ensure_ascii=False) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def setup_tracing(
    span_log: str | Path,
    *,
    endpoint: str | None = None,
    project_name: str = "jira-mission-control",
) -> bool:
    global _PROVIDER, _SPAN_LOG
    if _PROVIDER is not None:
        return True
    _SPAN_LOG = Path(span_log)
    resource = Resource.create(
        {
            "service.name": project_name,
            "openinference.project.name": project_name,
            "phoenix.project.name": project_name,
        }
    )
    provider = TracerProvider(resource=resource)
    resolved_endpoint = endpoint or os.environ.get("PHOENIX_COLLECTOR_ENDPOINT")
    if resolved_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            exporter = OTLPSpanExporter(
                endpoint=f"{resolved_endpoint.rstrip('/')}/v1/traces",
                timeout=5,
            )
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except Exception:
            pass
    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(_SPAN_LOG)))
    trace.set_tracer_provider(provider)
    _PROVIDER = provider
    return True


def shutdown_tracing(timeout_millis: int = 5000) -> None:
    global _PROVIDER
    if _PROVIDER is None:
        return
    try:
        _PROVIDER.force_flush(timeout_millis)
    except Exception:
        pass
    try:
        _PROVIDER.shutdown()
    except Exception:
        pass
    _PROVIDER = None


def _otel_attrs(attrs: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in attrs.items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            result[key] = value
        else:
            result[key] = json.dumps(value, ensure_ascii=False)
    return result


def add_attrs(current_span, **attrs: Any) -> None:
    for key, value in _otel_attrs(attrs).items():
        current_span.set_attribute(key, value)


@contextmanager
def span(name: str, **attrs: Any):
    tracer = trace.get_tracer("jira-mission-control")
    with tracer.start_as_current_span(name) as current:
        add_attrs(current, **attrs)
        yield current


class TracingSession:
    """Per-run tracer provider with a local JSONL mirror."""

    def __init__(
        self,
        span_log: str | Path,
        *,
        endpoint: str | None = None,
        project_name: str = "jira-mission-control",
    ) -> None:
        self.span_log = Path(span_log)
        resource = Resource.create(
            {
                "service.name": project_name,
                "openinference.project.name": project_name,
                "phoenix.project.name": project_name,
            }
        )
        self.provider = TracerProvider(resource=resource)
        resolved_endpoint = endpoint or os.environ.get("PHOENIX_COLLECTOR_ENDPOINT")
        if resolved_endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                    OTLPSpanExporter,
                )

                exporter = OTLPSpanExporter(
                    endpoint=f"{resolved_endpoint.rstrip('/')}/v1/traces",
                    timeout=5,
                )
                self.provider.add_span_processor(BatchSpanProcessor(exporter))
            except Exception:
                pass
        self.provider.add_span_processor(
            SimpleSpanProcessor(JsonlSpanExporter(self.span_log))
        )
        self.tracer = self.provider.get_tracer("jira-mission-control")

    @contextmanager
    def span(self, name: str, **attrs: Any):
        with self.tracer.start_as_current_span(name) as current:
            add_attrs(current, **attrs)
            yield current

    def shutdown(self) -> None:
        try:
            self.provider.force_flush(5000)
        except Exception:
            pass
        try:
            self.provider.shutdown()
        except Exception:
            pass
