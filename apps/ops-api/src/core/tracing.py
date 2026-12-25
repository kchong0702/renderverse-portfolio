from __future__ import annotations

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from src.core.config import Settings

_propagator = TraceContextTextMapPropagator()


def configure_tracing(settings: Settings) -> None:
    """Export traces to the OTLP endpoint when tracing is enabled"""
    obs = settings.observability
    if not obs.tracing_enabled:
        return
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": obs.service_name,
                "service.version": settings.app.version,
                "deployment.environment": settings.app.env,
            }
        )
    )
    endpoint = f"{str(obs.otlp_endpoint).rstrip('/')}/v1/traces"
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint)))
    trace.set_tracer_provider(provider)


def shutdown_tracing() -> None:
    """Send the traces still waiting and stop exporting"""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.shutdown()


def current_traceparent() -> str | None:
    """The traceparent of the current span; None outside a trace"""
    carrier: dict[str, str] = {}
    _propagator.inject(carrier)
    return carrier.get("traceparent")


def trace_context(traceparent: str | None) -> Context:
    """The context that continues the traceparent's trace; empty for None"""
    return _propagator.extract({"traceparent": traceparent} if traceparent else {})


__all__ = [
    "configure_tracing",
    "current_traceparent",
    "shutdown_tracing",
    "trace_context",
]
