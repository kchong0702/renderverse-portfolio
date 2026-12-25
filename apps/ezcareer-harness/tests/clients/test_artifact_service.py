import json
from base64 import b64decode, b64encode

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from src.clients.artifact_service import ArtifactServiceClient


def _convert(request: httpx.Request) -> httpx.Response:
    """Converts a file by prefixing %PDF, and refuses an empty one"""
    file = b64decode(json.loads(request.content)["file"])
    if not file:
        return httpx.Response(
            422, json={"detail": "upload a PDF or a Word (.docx) file"}
        )
    return httpx.Response(200, json={"pdf": b64encode(b"%PDF " + file).decode()})


def _client() -> ArtifactServiceClient:
    """An ArtifactServiceClient on a fake artifact-service that converts files"""
    return ArtifactServiceClient(
        httpx.AsyncClient(
            transport=httpx.MockTransport(_convert),
            base_url="http://artifact-service",
        )
    )


async def test_convert_returns_the_file_as_a_pdf():
    assert await _client().convert(b"word") == b"%PDF word"


async def test_a_file_artifact_service_refuses_raises():
    with pytest.raises(httpx.HTTPStatusError) as raised:
        await _client().convert(b"")

    assert raised.value.response.status_code == 422


async def test_a_call_passes_the_current_trace_on():
    trace.set_tracer_provider(TracerProvider())
    sent = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["traceparent"])
        return _convert(request)

    client = ArtifactServiceClient(
        httpx.AsyncClient(
            transport=httpx.MockTransport(respond), base_url="http://artifact-service"
        )
    )
    with trace.get_tracer("test").start_as_current_span("run") as span:
        await client.convert(b"word")

    [traceparent] = sent
    trace_id = trace.format_trace_id(span.get_span_context().trace_id)
    assert traceparent.split("-")[1] == trace_id
