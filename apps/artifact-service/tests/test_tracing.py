from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.app.app import create_app

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


def test_a_request_joins_the_callers_trace():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    TestClient(create_app()).get(
        "/artifact-service/v1/templates?kind=resume",
        headers={"traceparent": f"00-{TRACE_ID}-b7ad6b7169203331-01"},
    )

    [span] = exporter.get_finished_spans()
    assert trace.format_trace_id(span.context.trace_id) == TRACE_ID
