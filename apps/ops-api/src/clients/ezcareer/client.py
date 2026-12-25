from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

import httpx2
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from src.clients.ezcareer.a2a import (
    A2ATaskStatus,
    Artifact,
    ArtifactUpdate,
    ListTasksParams,
    ListTasksRequest,
    ListTasksSuccess,
    Message,
    SendMessageConfiguration,
    SendMessageError,
    SendMessageParams,
    SendMessageRequest,
    SendMessageSuccess,
    StatusUpdate,
    StepData,
    StreamResult,
    StreamSuccess,
    Task,
    TaskIdParams,
    TaskRequest,
    TaskSuccess,
)
from src.clients.ezcareer.exceptions import AgentRunFailed, HarnessUnreachable
from src.clients.ezcareer.messages import new_message, tool_results_message
from src.clients.ezcareer.schemas import (
    ExecuteTool,
    Failed,
    ModelCatalog,
    Published,
    RecordUsage,
    RunEvent,
    RunMetadata,
    StepUpdate,
    SummaryUpdate,
    Text,
    Thinking,
    ThreadSummary,
    ToolsRequested,
)
from src.clients.ezcareer.task_events import (
    TaskStatus,
    failure,
    model_usage,
    status_events,
    tool_requests,
)
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict, NotFound, ServiceUnavailable

_HEADERS = {"A2A-Version": "1.0", "Content-Type": "application/json"}


def _text(artifact: Artifact) -> str:
    """The artifact's text parts joined"""
    return "".join(part.text or "" for part in artifact.parts)


def _final_response(executable: str, artifacts: list[Artifact]) -> str | None:
    """The final response's text, which the harness publishes as the artifact named
    after the executable; None until the task has one"""
    return next(
        (_text(artifact) for artifact in artifacts if artifact.name == executable),
        None,
    )


def _progress(artifact: Artifact) -> Thinking | Text | Published:
    """What a streamed chunk of an artifact other than the final response shows: the
    model's thinking, its text, or an artifact it published"""
    match artifact.name:
        case "thinking":
            return Thinking(turn=artifact.artifact_id, text=_text(artifact))
        case "text":
            return Text(turn=artifact.artifact_id, text=_text(artifact))
        case _:
            [part] = artifact.parts
            return Published(name=artifact.name, data=part.data)


class EzcareerClient:
    def __init__(
        self,
        settings: EzcareerSettings,
        record_usage: RecordUsage,
        transport: httpx2.AsyncBaseTransport | None = None,
    ):
        """One HTTP client for the app's lifetime, keeping each model call's usage with
        record_usage; tests pass a mock transport"""
        self._http = httpx2.AsyncClient(
            base_url=settings.url,
            timeout=settings.timeout_seconds,
            transport=transport,
        )
        HTTPX2ClientInstrumentor.instrument_client(self._http)
        self.run_timeout_seconds = settings.run_timeout_seconds
        self._record_usage = record_usage

    async def models(self) -> ModelCatalog:
        """The models ezcareer-harness offers, by provider"""
        try:
            response = await self._http.get("models")
            response.raise_for_status()
            return ModelCatalog.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as error:
            raise ServiceUnavailable(
                "ezcareer-harness did not return its models; try again later"
            ) from error

    async def run_workflow(
        self,
        workflow: str,
        *,
        user_id: UUID,
        context_id: str,
        data: BaseModel,
        metadata: RunMetadata | None,
        execute_tool: ExecuteTool,
    ) -> JsonValue:
        """A workflow's output on the input data, running each tool its task pauses on;
        AgentRunFailed when it fails, ServiceUnavailable when it asks for input"""
        message = new_message(context_id, uuid4().hex, "", data)
        recorded: set[str] = set()
        try:
            while True:
                response = await self._http.post(
                    f"a2a/{workflow}",
                    content=SendMessageRequest(
                        id=uuid4().hex,
                        params=SendMessageParams(message=message, metadata=metadata),
                    ).model_dump_json(),
                    headers=_HEADERS,
                    timeout=self.run_timeout_seconds,
                )
                response.raise_for_status()
                outcome = TypeAdapter(
                    SendMessageSuccess | SendMessageError
                ).validate_json(response.content)
                if isinstance(outcome, SendMessageError):
                    raise AgentRunFailed(outcome.error.message, None)
                task = outcome.result.task
                for entry in task.history:
                    if entry.message_id not in recorded and (
                        usage := model_usage(entry)
                    ):
                        recorded.add(entry.message_id)
                        await self._record_usage(user_id, context_id, task.id, usage)
                status = task.status
                match status.state:
                    case "TASK_STATE_COMPLETED":
                        [artifact] = [a for a in task.artifacts if a.name == workflow]
                        [part] = artifact.parts
                        return part.data if part.text is None else part.text
                    case "TASK_STATE_INPUT_REQUIRED" if requests := tool_requests(
                        status
                    ):
                        results = await asyncio.gather(
                            *(
                                execute_tool(task.id, interrupt_id, request)
                                for interrupt_id, request in requests
                            )
                        )
                        message = tool_results_message(
                            context_id,
                            task.id,
                            [
                                (interrupt_id, result)
                                for (interrupt_id, _), result in zip(
                                    requests, results, strict=True
                                )
                            ],
                        )
                    case "TASK_STATE_INPUT_REQUIRED" if status.message:
                        raise ServiceUnavailable(
                            f"{workflow} asked for input ops cannot give"
                        )
                    case _:
                        failed = failure(status)
                        raise AgentRunFailed(failed.reason, failed.next)
        except (httpx2.HTTPError, ValueError) as error:
            raise ServiceUnavailable(
                f"ezcareer-harness did not answer {workflow}; try again later"
            ) from error

    async def submit(
        self, agent: str, message: Message, metadata: RunMetadata | None
    ) -> str | Failed:
        """Send an agent the message and return its task's id as soon as the task
        exists, or why the harness refused it; HarnessUnreachable when unreachable"""
        try:
            response = await self._http.post(
                f"a2a/{agent}",
                content=SendMessageRequest(
                    id=uuid4().hex,
                    params=SendMessageParams(
                        message=message,
                        metadata=metadata,
                        configuration=SendMessageConfiguration(return_immediately=True),
                    ),
                ).model_dump_json(),
                headers=_HEADERS,
            )
            response.raise_for_status()
        except httpx2.HTTPError as error:
            raise HarnessUnreachable(
                f"ezcareer-harness did not take the message for {agent}"
            ) from error
        try:
            outcome = TypeAdapter(SendMessageSuccess | SendMessageError).validate_json(
                response.content
            )
        except ValidationError:
            return Failed(
                reason=f"ezcareer-harness did not answer {agent}; try again later"
            )
        if isinstance(outcome, SendMessageError):
            return Failed(reason=outcome.error.message)
        return outcome.result.task.id

    async def _events_after_refusal(
        self, executable: str, task_id: str, context_id: str, reason: str
    ) -> list[RunEvent | ToolsRequested]:
        """How a task the stream refused stands, or a failure with the refusal's
        reason when it has not ended"""
        found = await self.status(executable, task_id, context_id, None)
        return (
            found.status_events
            if found and found.status_events
            else [Failed(reason=reason)]
        )

    async def _working_step(
        self, user_id: UUID, context_id: str, task_id: str, status: A2ATaskStatus
    ) -> StepUpdate | None:
        """The step a working status shows, or None once the model call usage it
        carries is kept"""
        if usage := model_usage(status.message):
            await self._record_usage(user_id, context_id, task_id, usage)
            return None
        if status.message is None:
            return None
        return StepUpdate(
            step=StepData.model_validate(status.message.parts[0].data).step
        )

    async def subscribe(
        self, executable: str, user_id: UUID, context_id: str, task_id: str
    ) -> AsyncIterator[RunEvent | ToolsRequested]:
        """A task's events from where it stands until it asks for tools, pauses or
        ends, keeping each call's usage; HarnessUnreachable when the stream breaks"""
        final_response = None
        try:
            async with self._http.sse(
                f"a2a/{executable}",
                method="POST",
                content=TaskRequest(
                    id=uuid4().hex,
                    method="SubscribeToTask",
                    params=TaskIdParams(id=task_id),
                ).model_dump_json(),
                headers=_HEADERS,
                timeout=self.run_timeout_seconds,
            ) as source:
                async for event in source:
                    match TypeAdapter(StreamSuccess | SendMessageError).validate_json(
                        event.data
                    ):
                        case SendMessageError(error=error):
                            for ending in await self._events_after_refusal(
                                executable, task_id, context_id, error.message
                            ):
                                yield ending
                            return
                        case StreamSuccess(result=StreamResult(task=Task() as task)):
                            final_response = (
                                _final_response(executable, task.artifacts)
                                or final_response
                            )
                            if ending := status_events(
                                task_id, task.status, final_response
                            ):
                                for ended in ending:
                                    yield ended
                                return
                        case StreamSuccess(
                            result=StreamResult(
                                artifact_update=ArtifactUpdate(artifact=artifact)
                            )
                        ) if artifact.name == executable:
                            final_response = _text(artifact)
                        case StreamSuccess(
                            result=StreamResult(
                                artifact_update=ArtifactUpdate(artifact=artifact)
                            )
                        ):
                            yield _progress(artifact)
                        case StreamSuccess(
                            result=StreamResult(
                                status_update=StatusUpdate(status=status)
                            )
                        ) if status.state == "TASK_STATE_WORKING":
                            if step := await self._working_step(
                                user_id, context_id, task_id, status
                            ):
                                yield step
                        case StreamSuccess(
                            result=StreamResult(
                                status_update=StatusUpdate(status=status)
                            )
                        ):
                            if ending := status_events(task_id, status, final_response):
                                for ended in ending:
                                    yield ended
                                return
        except httpx2.SSEError as error:
            found = await self.status(executable, task_id, context_id, None)
            if found is None or not found.status_events:
                raise HarnessUnreachable(
                    f"ezcareer-harness would not stream the {executable} task"
                ) from error
            for ending in found.status_events:
                yield ending
            return
        except httpx2.HTTPError as error:
            raise HarnessUnreachable(
                f"The {executable} stream broke before the task paused or ended"
            ) from error
        except ValidationError:
            yield Failed(
                reason=f"ezcareer-harness did not answer {executable}; try again later"
            )
            return
        raise HarnessUnreachable(
            f"The {executable} stream ended before the task paused or ended"
        )

    async def _latest_task_since(
        self, executable: str, context_id: str, since: datetime | None
    ) -> Task | None:
        """The context's latest task whose status changed since `since`, if any"""
        if since is None:
            return None
        response = await self._http.post(
            f"a2a/{executable}",
            content=ListTasksRequest(
                id=uuid4().hex,
                params=ListTasksParams(
                    context_id=context_id, status_timestamp_after=since
                ),
            ).model_dump_json(),
            headers=_HEADERS,
        )
        response.raise_for_status()
        found = TypeAdapter(ListTasksSuccess | SendMessageError).validate_json(
            response.content
        )
        return (
            found.result.tasks[0]
            if isinstance(found, ListTasksSuccess) and found.result.tasks
            else None
        )

    async def status(
        self,
        executable: str,
        task_id: str | None,
        context_id: str,
        since: datetime | None,
    ) -> TaskStatus | None:
        """Where a task stands, by GetTask, or ListTasks on the context since `since`
        when its id is unknown; None when there is no such task"""
        try:
            if task_id:
                found = await self._task_rpc(executable, "GetTask", task_id)
                task = found.result if isinstance(found, TaskSuccess) else None
            else:
                task = await self._latest_task_since(executable, context_id, since)
        except (httpx2.HTTPError, ValueError) as error:
            raise HarnessUnreachable(
                f"ezcareer-harness did not say where the {executable} task stands"
            ) from error
        if task is None:
            return None
        return TaskStatus(
            task_id=task.id,
            status_events=status_events(
                task.id, task.status, _final_response(executable, task.artifacts)
            ),
        )

    async def cancel(self, executable: str, task_id: str, context_id: str) -> None:
        """Stop a task of the context; NotFound when it is another context's, and a
        task that already ended stays as it is"""
        try:
            task = await self._task_rpc(executable, "GetTask", task_id)
            if (
                not isinstance(task, TaskSuccess)
                or task.result.context_id != context_id
            ):
                raise NotFound("No such task")
            await self._task_rpc(executable, "CancelTask", task_id)
        except (httpx2.HTTPError, ValueError) as error:
            raise ServiceUnavailable(
                f"ezcareer-harness did not stop {executable}; try again later"
            ) from error

    async def _task_rpc(
        self, executable: str, method: Literal["GetTask", "CancelTask"], task_id: str
    ) -> TaskSuccess | SendMessageError:
        """Read or cancel one of the executable's tasks"""
        response = await self._http.post(
            f"a2a/{executable}",
            content=TaskRequest(
                id=uuid4().hex, method=method, params=TaskIdParams(id=task_id)
            ).model_dump_json(),
            headers=_HEADERS,
        )
        response.raise_for_status()
        return TypeAdapter(TaskSuccess | SendMessageError).validate_json(
            response.content
        )

    async def summary(self, thread_id: str, agent: str) -> ThreadSummary:
        """What the agent remembers of a thread's earlier messages"""
        try:
            response = await self._http.get(
                f"threads/{thread_id}/summary", params={"agent": agent}
            )
            response.raise_for_status()
            return ThreadSummary.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as error:
            raise ServiceUnavailable(
                "ezcareer-harness did not return the summary; try again later"
            ) from error

    async def update_summary(
        self, thread_id: str, agent: str, update: SummaryUpdate
    ) -> ThreadSummary:
        """Replace the agent's summary of a thread with the user's edit; NotFound
        before the agent summarised it, Conflict while a reply runs or waits"""
        try:
            response = await self._http.put(
                f"threads/{thread_id}/summary",
                params={"agent": agent},
                content=update.model_dump_json(),
                headers={"Content-Type": "application/json"},
            )
            if response.status_code == 404:
                raise NotFound("There is no summary to edit yet")
            if response.status_code == 409:
                raise Conflict(
                    "Wait for the current reply to finish before editing the summary"
                )
            response.raise_for_status()
            return ThreadSummary.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as error:
            raise ServiceUnavailable(
                "ezcareer-harness did not save the summary; try again later"
            ) from error

    async def aclose(self) -> None:
        """Close the HTTP client's connections"""
        await self._http.aclose()


__all__ = ["EzcareerClient"]
