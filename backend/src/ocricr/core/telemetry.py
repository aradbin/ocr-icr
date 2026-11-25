"""Tracing and metrics with PII-safe attributes (ADR 0034, threat T60).

- **Tracing:** OpenTelemetry. Span attributes go through ``safe_attributes``, which accepts only
  safe values (``ocricr.core.safe``): IDs, enums, small numbers, ``SafeStr``. Nothing is exported by
  default; nothing leaves the premises unless the bank points an exporter at its own collector.
- **Metrics:** Prometheus (``prometheus-client``) on an internal port. Label values are code-defined
  (job kind, outcome), never content, and never IDs (unbounded label sets).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import Enum
from typing import Final

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.util.types import AttributeValue

from ocricr.core.ids import EntityId
from ocricr.core.safe import UnsafeValueError, value_problem

SERVICE_NAMESPACE = "ocricr"
_ATTRIBUTE_KEY: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")


def safe_attributes(fields: Mapping[str, object]) -> dict[str, AttributeValue]:
    """Span attributes from safe values only. Raises ``UnsafeValueError`` naming the key.

    Keys are dotted snake_case names (OpenTelemetry style, e.g. ``job.kind``).
    """
    out: dict[str, AttributeValue] = {}
    for key, value in fields.items():
        if not _ATTRIBUTE_KEY.fullmatch(key) or len(key) > 64:
            raise UnsafeValueError("attribute keys must be dotted snake_case names")
        problem = value_problem(value)
        if problem is not None:
            raise UnsafeValueError(f"attribute {key!r}: {problem}")
        if value is None:
            continue
        if isinstance(value, bool | int | float):
            out[key] = value
        elif isinstance(value, Enum):
            out[key] = str(value.value)
        elif isinstance(value, EntityId):
            out[key] = str(value)
        elif isinstance(value, tuple | list | frozenset):
            out[key] = [str(v) for v in value]
        else:
            out[key] = str(value)
    return out


def configure_tracing(service: str, processors: tuple[SpanProcessor, ...] = ()) -> TracerProvider:
    """Install a tracer provider for this process. Without processors, spans are recorded nowhere.

    Exporters (e.g. OTLP to the bank's own collector) are added as processors by configuration.
    """
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.namespace": SERVICE_NAMESPACE})
    )
    for processor in processors:
        provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    return provider
