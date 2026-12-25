from __future__ import annotations

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from observability.logging import configure_logging
from observability.metrics import configure_metrics
from observability.settings import ObservabilitySettings
from observability.tracing import configure_tracing


def configure_observability(
    obs: ObservabilitySettings, *, version: str, env: str
) -> None:
    """Set up logging, and export traces and metrics when they are enabled"""
    configure_logging(obs, env)
    resource = Resource.create(
        {
            "service.name": obs.service_name,
            "service.version": version,
            "deployment.environment": env,
        }
    )
    if obs.tracing_enabled:
        configure_tracing(obs, resource)
    if obs.metrics_enabled:
        configure_metrics(obs, resource)


def shutdown_observability() -> None:
    """Send the metrics and traces still waiting and stop exporting"""
    meter_provider = metrics.get_meter_provider()
    if isinstance(meter_provider, MeterProvider):
        meter_provider.shutdown()
    tracer_provider = trace.get_tracer_provider()
    if isinstance(tracer_provider, TracerProvider):
        tracer_provider.shutdown()


__all__ = ["configure_observability", "shutdown_observability"]
