from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import BaseModel, JsonValue

from src.clients.ezcareer import AgentRunFailed, EzcareerClient, Usage
from src.clients.ezcareer.schemas import NextScreen
from src.core.config import EzcareerSettings
from src.core.exceptions import ServiceUnavailable
from src.core.runners import ToolExecutor, WorkflowRunner


class _Input(BaseModel):
    pass


async def _ignore_usage(user_id: UUID, thread_id: str, task_id: str, usage: Usage):
    """Keeps no usage"""


async def _run(status: dict, factory, artifacts: list | None = None) -> JsonValue:
    """What run_workflow gives for a workflow whose task ends with status"""

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "result": {
                    "task": {
                        "id": "task-1",
                        "status": status,
                        "artifacts": artifacts or [],
                    }
                }
            },
        )

    client = EzcareerClient(
        EzcareerSettings(url="http://harness.test/ezcareer/"),
        _ignore_usage,
        httpx2.MockTransport(answer),
    )
    return await WorkflowRunner(client, ToolExecutor([], factory)).run_workflow(
        uuid4(), "agent", _Input(), None
    )


async def test_a_completed_workflow_gives_its_output(factory):
    output = await _run(
        {"state": "TASK_STATE_COMPLETED"},
        factory,
        [{"name": "agent", "parts": [{"text": "Drafted."}]}],
    )

    assert output == "Drafted."


async def test_a_failed_workflow_raises_its_reason_and_the_screen_that_would_help(
    factory,
):
    portfolio = {"label": "Add a fact in Portfolio", "screen": "portfolio"}

    with pytest.raises(AgentRunFailed) as failed:
        await _run(
            {
                "state": "TASK_STATE_FAILED",
                "message": {
                    "parts": [
                        {"text": "No facts to draft from"},
                        {"data": {"next": portfolio}},
                    ]
                },
            },
            factory,
        )

    assert (failed.value.message, failed.value.next) == (
        "No facts to draft from",
        NextScreen.model_validate(portfolio),
    )


async def test_a_workflow_that_asks_for_input_is_unavailable(factory):
    with pytest.raises(ServiceUnavailable, match="agent asked for input"):
        await _run(
            {
                "state": "TASK_STATE_INPUT_REQUIRED",
                "message": {"parts": [{"data": {"label": "Which?"}}]},
            },
            factory,
        )
