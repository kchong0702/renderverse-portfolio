from collections.abc import Callable, Iterator, Sequence
from typing import Any, override

import pytest
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry import trace
from opentelemetry.metrics import _internal as metrics_api
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    MetricsData,
)
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.util._once import Once

from observability import (
    LangChainObservabilitySettings,
    metrics,
    shutdown_observability,
    tracing,
)


class FakeSpanExporter(SpanExporter):
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.spans: list[ReadableSpan] = []

    @override
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    @override
    def shutdown(self) -> None:
        pass


class FakeMetricExporter(MetricExporter):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        self.kwargs = kwargs
        self.batches: list[MetricsData] = []

    @override
    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any
    ) -> MetricExportResult:
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    @override
    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    @override
    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        pass


@pytest.fixture(autouse=True)
def _reset_observability() -> Iterator[None]:
    yield
    LangChainInstrumentor().uninstrument()
    shutdown_observability()
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE = Once()
    metrics_api._METER_PROVIDER = None
    metrics_api._METER_PROVIDER_SET_ONCE = Once()


@pytest.fixture
def make_settings() -> Callable[..., LangChainObservabilitySettings]:
    """Settings of a service named "service" with the given overrides"""

    def factory(**overrides: Any) -> LangChainObservabilitySettings:
        return LangChainObservabilitySettings(service_name="service", **overrides)

    return factory


@pytest.fixture
def span_exporters(monkeypatch: pytest.MonkeyPatch) -> list[FakeSpanExporter]:
    created: list[FakeSpanExporter] = []

    def factory(**kwargs: Any) -> FakeSpanExporter:
        created.append(FakeSpanExporter(**kwargs))
        return created[-1]

    monkeypatch.setattr(tracing, "OTLPSpanExporter", factory)
    return created


@pytest.fixture
def metric_exporters(monkeypatch: pytest.MonkeyPatch) -> list[FakeMetricExporter]:
    created: list[FakeMetricExporter] = []

    def factory(**kwargs: Any) -> FakeMetricExporter:
        created.append(FakeMetricExporter(**kwargs))
        return created[-1]

    monkeypatch.setattr(metrics, "OTLPMetricExporter", factory)
    return created
