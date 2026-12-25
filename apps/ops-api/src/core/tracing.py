from __future__ import annotations

from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_propagator = TraceContextTextMapPropagator()


def current_traceparent() -> str | None:
    """The traceparent of the current span; None outside a trace"""
    carrier: dict[str, str] = {}
    _propagator.inject(carrier)
    return carrier.get("traceparent")


def trace_context(traceparent: str | None) -> Context:
    """The context that continues the traceparent's trace; empty for None"""
    return _propagator.extract({"traceparent": traceparent} if traceparent else {})


__all__ = ["current_traceparent", "trace_context"]
