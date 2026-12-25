from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from observability.otlp import build_endpoint, parse_headers
from observability.settings import ObservabilitySettings


def configure_tracing(obs: ObservabilitySettings, resource: Resource) -> None:
    """Export traces to the OTLP endpoint"""
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(
        endpoint=build_endpoint(obs, "traces"),
        headers=parse_headers(obs),
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)


__all__ = ["configure_tracing"]
