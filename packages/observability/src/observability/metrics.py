from __future__ import annotations

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from observability.otlp import build_endpoint, parse_headers
from observability.settings import ObservabilitySettings


def configure_metrics(obs: ObservabilitySettings, resource: Resource) -> None:
    """Export metrics to the OTLP endpoint"""
    exporter = OTLPMetricExporter(
        endpoint=build_endpoint(obs, "metrics"),
        headers=parse_headers(obs),
    )
    reader = PeriodicExportingMetricReader(
        exporter, export_interval_millis=obs.metrics_export_interval_ms
    )
    metrics.set_meter_provider(
        MeterProvider(resource=resource, metric_readers=[reader])
    )


__all__ = ["configure_metrics"]
