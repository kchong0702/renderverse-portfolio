from typing import TypedDict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.graph import END, START, StateGraph
from opentelemetry import metrics as metrics_api
from opentelemetry import trace as trace_api

from observability import configure_observability, shutdown_observability
from observability.fastapi import instrument_fastapi
from observability.langchain import instrument_langchain
from observability.otlp import build_endpoint, parse_headers

ENDPOINT = "http://collector:4318"
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
TRACEPARENT = f"00-{TRACE_ID}-b7ad6b7169203331-01"


@pytest.mark.parametrize(
    ("endpoint", "signal", "expected"),
    [
        ("http://collector:4318", "traces", "http://collector:4318/v1/traces"),
        ("http://collector:4318/", "metrics", "http://collector:4318/v1/metrics"),
        (
            "http://collector:4318/v1/metrics",
            "metrics",
            "http://collector:4318/v1/metrics",
        ),
    ],
)
def test_build_endpoint(make_settings, endpoint, signal, expected):
    assert build_endpoint(make_settings(otlp_endpoint=endpoint), signal) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("  ", None),
        ("Authorization=Basic YWJj==", {"Authorization": "Basic YWJj=="}),
        ("X-Org = acme, X-Env=dev,", {"X-Org": "acme", "X-Env": "dev"}),
    ],
)
def test_parse_headers(make_settings, raw, expected):
    assert parse_headers(make_settings(otlp_headers=raw)) == expected


def test_disabled_signals_keep_noop_providers(
    make_settings, span_exporters, metric_exporters
):
    configure_observability(make_settings(), version="1.2.3", env="dev")

    assert span_exporters == [] and metric_exporters == []
    assert isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)
    assert isinstance(
        metrics_api.get_meter_provider(), metrics_api._internal._ProxyMeterProvider
    )


def test_tracing_exports_spans(make_settings, span_exporters):
    settings = make_settings(
        tracing_enabled=True,
        otlp_endpoint=ENDPOINT,
        otlp_headers="Authorization=Bearer token",
    )
    configure_observability(settings, version="1.2.3", env="dev")

    with trace_api.get_tracer("test").start_as_current_span("hello"):
        pass
    shutdown_observability()

    [exporter] = span_exporters
    assert exporter.kwargs == {
        "endpoint": f"{ENDPOINT}/v1/traces",
        "headers": {"Authorization": "Bearer token"},
    }
    [span] = exporter.spans
    assert span.name == "hello"
    assert span.resource.attributes["service.name"] == "service"
    assert span.resource.attributes["service.version"] == "1.2.3"
    assert span.resource.attributes["deployment.environment"] == "dev"


def test_metrics_exports_on_shutdown(make_settings, metric_exporters):
    settings = make_settings(metrics_enabled=True, otlp_endpoint=ENDPOINT)
    configure_observability(settings, version="1.2.3", env="dev")

    counter = metrics_api.get_meter("test").create_counter("test.requests")
    counter.add(2)
    counter.add(1)
    shutdown_observability()

    [exporter] = metric_exporters
    assert exporter.kwargs == {"endpoint": f"{ENDPOINT}/v1/metrics", "headers": None}
    exported = {
        metric.name: (resource_metrics.resource, metric)
        for batch in exporter.batches
        for resource_metrics in batch.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
    }
    resource, metric = exported["test.requests"]
    assert sum(point.value for point in metric.data.data_points) == 3
    assert resource.attributes["service.name"] == "service"


class _State(TypedDict):
    count: int


@pytest.mark.parametrize("instrumentations", [["langchain"], []])
def test_langgraph_runs_are_traced_when_the_instrumentation_is_on(
    make_settings, span_exporters, instrumentations
):
    settings = make_settings(
        tracing_enabled=True,
        otlp_endpoint=ENDPOINT,
        instrumentations=instrumentations,
        trace_redaction={"hide_inputs": True},
    )
    configure_observability(settings, version="1.2.3", env="dev")
    instrument_langchain(settings)

    builder = StateGraph(_State)
    builder.add_node("increment", lambda state: {"count": state["count"] + 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    assert builder.compile().invoke({"count": 1}) == {"count": 2}
    shutdown_observability()

    [exporter] = span_exporters
    traced = {span.name: span.attributes for span in exporter.spans}
    assert ("increment" in traced) == bool(instrumentations)
    assert all(
        attributes["input.value"] == "__REDACTED__" for attributes in traced.values()
    )


def test_requests_join_the_callers_trace_except_untraced_urls(
    make_settings, span_exporters
):
    settings = make_settings(tracing_enabled=True, otlp_endpoint=ENDPOINT)
    configure_observability(settings, version="1.2.3", env="dev")
    app = FastAPI()
    for path in ("/service/health", "/service/files/1", "/service/items"):
        app.add_api_route(path, lambda: None)
    instrument_fastapi(app, "/files/")
    client = TestClient(app)

    client.get("/service/health")
    client.get("/service/files/1")
    client.get("/service/items", headers={"traceparent": TRACEPARENT})
    shutdown_observability()

    [exporter] = span_exporters
    [span] = exporter.spans
    assert span.name == "GET /service/items"
    assert trace_api.format_trace_id(span.context.trace_id) == TRACE_ID
