from fastapi.testclient import TestClient
from opentelemetry import trace

from src.app.app import create_app

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


def test_a_request_joins_the_callers_trace(spans):
    TestClient(create_app()).get(
        "/ezcareer/models",
        headers={"traceparent": f"00-{TRACE_ID}-b7ad6b7169203331-01"},
    )

    [span] = spans.get_finished_spans()
    assert trace.format_trace_id(span.context.trace_id) == TRACE_ID
