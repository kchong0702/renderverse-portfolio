import asyncio

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from src import worker
from src.core.config import ObservabilitySettings
from src.core.tracing import current_traceparent, trace_context
from tests.conftest import PREFIX, a2a_task
from tests.test_worker import _quick

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
TRACEPARENT = f"00-{TRACE_ID}-b7ad6b7169203331-01"


@pytest.fixture(scope="module")
def exporter() -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return exporter


@pytest.fixture
def spans(exporter: InMemorySpanExporter) -> InMemorySpanExporter:
    exporter.clear()
    return exporter


async def test_one_trace_runs_from_the_request_through_the_worker_to_the_harness(
    app, client, harness, spans
):
    _quick(app)
    await client.put(
        f"{PREFIX}/settings/connections/jsearch", json={"api_key": "rapidapi-key"}
    )
    harness.outcomes = [
        a2a_task("COMPLETED", artifact_parts=[{"data": {"jobs": [], "unranked": []}}])
    ]
    spans.clear()
    await client.post(f"{PREFIX}/jobs/find", headers={"traceparent": TRACEPARENT})
    stop = asyncio.Event()

    async def until_done() -> None:
        while (await client.get(f"{PREFIX}/jobs/runs/latest")).json()[
            "status"
        ] != "done":
            await asyncio.sleep(0.02)
        stop.set()

    await asyncio.wait_for(
        asyncio.gather(worker.run(app.state.container, stop), until_done()), 10
    )

    [request] = harness.received
    _, trace_id, parent_id, _ = request.headers["traceparent"].split("-")
    assert trace_id == TRACE_ID
    joined = {
        span.name: span
        for span in spans.get_finished_spans()
        if trace.format_trace_id(span.context.trace_id) == TRACE_ID
    }
    assert set(joined) == {"POST /ops-api/v1/jobs/find", "process job_runs", "POST"}
    found, processed, called = (
        joined[name]
        for name in ("POST /ops-api/v1/jobs/find", "process job_runs", "POST")
    )
    assert processed.parent.span_id == found.context.span_id
    assert called.parent.span_id == processed.context.span_id
    assert trace.format_span_id(called.context.span_id) == parent_id


async def test_a_failed_attempt_shows_as_an_error(app, client, harness, spans):
    _quick(app)
    await client.put(
        f"{PREFIX}/settings/connections/jsearch", json={"api_key": "rapidapi-key"}
    )
    await client.post(f"{PREFIX}/jobs/find")
    harness.down = True
    stop = asyncio.Event()

    async def until_failed() -> None:
        while not (await client.get(f"{PREFIX}/jobs/runs/latest")).json()["error"]:
            await asyncio.sleep(0.02)
        stop.set()

    await asyncio.wait_for(
        asyncio.gather(worker.run(app.state.container, stop), until_failed()), 10
    )

    [processed] = [
        span for span in spans.get_finished_spans() if span.name == "process job_runs"
    ]
    assert processed.status.status_code is trace.StatusCode.ERROR


async def test_urls_carrying_a_secret_and_health_checks_are_not_traced(client, spans):
    await client.get("/ops-api/health")
    await client.get(f"{PREFIX}/files/user/sha?expires=1&signature=secret")
    await client.get(f"{PREFIX}/auth/github/callback?code=secret&state=secret")
    await client.get(f"{PREFIX}/integrations/google/callback?code=secret&state=secret")

    assert spans.get_finished_spans() == ()


def test_work_queued_outside_a_trace_starts_its_own():
    assert current_traceparent() is None
    assert not trace.get_current_span(trace_context(None)).get_span_context().is_valid


def test_tracing_needs_an_endpoint():
    with pytest.raises(ValidationError, match="otlp_endpoint is not set"):
        ObservabilitySettings(tracing_enabled=True)
