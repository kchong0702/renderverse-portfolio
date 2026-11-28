import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import timedelta
from uuid import UUID

from fastapi.sse import format_sse_event
from pydantic import BaseModel
from pydantic_core import to_json
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_delay,
    wait_exponential_jitter,
)

from src.clients.ezcareer import (
    Answer,
    Cancelled,
    Completed,
    Decisions,
    EzcareerClient,
    Failed,
    HarnessUnreachable,
    Message,
    Reconnected,
    Reconnecting,
    RunEvent,
    RunMetadata,
    TaskStarted,
    ToolsRequested,
    hitl_message,
    tool_results_message,
)
from src.core.config import EzcareerSettings
from src.core.exceptions import (
    Conflict,
    NotFound,
    ServiceException,
    ServiceUnavailable,
)
from src.core.logging import get_logger
from src.core.runners.agent_run_coordinator import AgentRunCoordinator
from src.core.runners.enums import AgentRunStatus
from src.core.runners.errors import HarnessGivenUp, RunLost
from src.core.runners.models import AgentRun
from src.core.runners.repository import RunRepository
from src.core.runners.tools import ToolExecutor
from src.db.base import utcnow

logger = get_logger(__name__)


class AgentRunner:
    def __init__(
        self,
        ezcareer: EzcareerClient,
        tools: ToolExecutor,
        repository: RunRepository,
        coordinator: AgentRunCoordinator,
        settings: EzcareerSettings,
    ):
        """Run chat turns with the harness's agents, executing the tools a turn pauses
        on, and keep each run's events so any process can stream them"""
        self._ezcareer = ezcareer
        """The harness"""

        self._tools = tools
        """What executes the tools a turn pauses on"""

        self._repository = repository
        """Where each run and its events are kept"""

        self._coordinator = coordinator
        """What owns the runs this process writes"""

        self._settings = settings
        """The retry hint each stream starts with and how a run reaches the harness
        again"""

    async def _resolve_abandoned_run(
        self, thread_id: str
    ) -> tuple[AgentRun, AsyncIterator[RunEvent]] | None:
        """The run ops-api gave up following on the thread and the events its task
        completed with; None when there is none or it stopped; Conflict if it won't"""
        if (run := await self._repository.get_abandoned_run(thread_id)) is None:
            return None
        task_id = run.task_id
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.stop_wait_seconds
        cancelled = False
        while True:
            try:
                found = await self._ezcareer.status(
                    run.agent, task_id, thread_id, run.created_at
                )
            except HarnessUnreachable as error:
                raise ServiceUnavailable(
                    "ezcareer-harness did not say how the last reply ended;"
                    " try again later"
                ) from error
            if found is None:
                return None
            task_id = found.task_id
            events = [
                e for e in found.status_events if not isinstance(e, ToolsRequested)
            ]
            match events[-1:]:
                case [Failed() | Cancelled()]:
                    return None
                case [Completed()]:
                    break
            if loop.time() >= deadline:
                raise Conflict("The last reply is still stopping; try again shortly")
            if cancelled:
                await asyncio.sleep(self._settings.reconnect_initial_wait_seconds)
            else:
                await self._ezcareer.cancel(run.agent, task_id, thread_id)
                cancelled = True

        async def ended() -> AsyncIterator[RunEvent]:
            """The events the finished task ended with"""
            for event in events:
                yield event

        return run, ended()

    async def start_run(
        self,
        user_id: UUID,
        thread_id: str,
        agent: str,
        run_metadata: RunMetadata | None,
    ) -> tuple[AgentRun, tuple[AgentRun, AsyncIterator[RunEvent]] | None]:
        """A new run of the user's agent on the thread once its abandoned run is
        resolved, with that run and its task's last events; Conflict while one runs"""
        abandoned = await self._resolve_abandoned_run(thread_id)
        run = await self._repository.create_run(user_id, thread_id, agent, run_metadata)
        return run, abandoned

    async def _tool_results_message(
        self, run: AgentRun, requested: ToolsRequested
    ) -> Message:
        """The message giving a paused task the results of the tools it asked for,
        executed together"""
        results = await asyncio.gather(
            *(
                self._tools.execute(
                    run.user_id, requested.task_id, interrupt_id, request
                )
                for interrupt_id, request in requested.requests
            )
        )
        return tool_results_message(
            run.thread_id,
            requested.task_id,
            [
                (interrupt_id, result)
                for (interrupt_id, _), result in zip(
                    requested.requests, results, strict=True
                )
            ],
        )

    async def _reconnect(
        self, run: AgentRun, task_id: str | None, announced: str | None
    ) -> AsyncIterator[RunEvent]:
        """Reach the harness again and follow task_id, or the run's newest task, on, as
        _turn_events does; past reconnect_seconds fail and raise HarnessGivenUp"""
        found = None
        retrying = AsyncRetrying(
            wait=wait_exponential_jitter(
                initial=self._settings.reconnect_initial_wait_seconds,
                max=self._settings.reconnect_max_wait_seconds,
            ),
            stop=stop_after_delay(self._settings.reconnect_seconds),
            retry=retry_if_exception_type(HarnessUnreachable),
            sleep=lambda _: asyncio.sleep(0),
            reraise=True,
        )
        try:
            async for attempt in retrying:
                delay = attempt.retry_state.upcoming_sleep
                yield Reconnecting(
                    attempt=attempt.retry_state.attempt_number,
                    retry_at=utcnow() + timedelta(seconds=delay),
                )
                await asyncio.sleep(delay)
                with attempt:
                    found = await self._ezcareer.status(
                        run.agent, task_id, run.thread_id, run.created_at
                    )
        except HarnessUnreachable as error:
            logger.warning("harness_given_up", run_id=run.id)
            yield Failed(
                reason="The assistant stopped responding. Send your message again."
            )
            if task_id:
                with suppress(ServiceException):
                    await self._ezcareer.cancel(run.agent, task_id, run.thread_id)
            raise HarnessGivenUp(run.id) from error
        yield Reconnected()
        if found is None:
            yield Failed(
                reason="The assistant lost this reply. Send your message again."
            )
            return
        if found.task_id != announced:
            yield TaskStarted(task_id=found.task_id)
        match found.status_events:
            case []:
                rest = self._turn_events(run, None, found.task_id)
            case [ToolsRequested() as requested]:
                rest = self._turn_events(
                    run,
                    await self._tool_results_message(run, requested),
                    found.task_id,
                )
            case events:
                for event in events:
                    yield event
                return
        async for event in rest:
            yield event

    async def _turn_events(
        self, run: AgentRun, message: Message | None, announced: str | None
    ) -> AsyncIterator[RunEvent]:
        """Send message if any, then follow its task, sending the tool results it asks
        for and TaskStarted unless the stream announced it already; reconnect if lost"""
        task_id = announced
        while True:
            try:
                if message:
                    sent = await self._ezcareer.submit(
                        run.agent, message, run.run_metadata
                    )
                    if isinstance(sent, Failed):
                        yield sent
                        return
                    if sent != task_id:
                        yield TaskStarted(task_id=sent)
                    task_id, message = sent, None
                requested = None
                async for event in self._ezcareer.subscribe(
                    run.agent, run.user_id, run.thread_id, task_id
                ):
                    if isinstance(event, ToolsRequested):
                        requested = event
                    else:
                        yield event
            except HarnessUnreachable as error:
                logger.warning("harness_lost", run_id=run.id, reason=str(error))
                async for event in self._reconnect(
                    run, message.task_id if message else task_id, task_id
                ):
                    yield event
                return
            if requested is None:
                return
            message = await self._tool_results_message(run, requested)

    def start_turn(self, run: AgentRun, message: Message) -> AsyncIterator[RunEvent]:
        """The events of the turn the user's message starts"""
        return self._turn_events(run, message, None)

    def continue_turn(
        self, run: AgentRun, task_id: str, answer: Answer | Decisions
    ) -> AsyncIterator[RunEvent]:
        """The rest of a paused task's events once it has the user's answer or
        decisions, announcing the task again"""
        return self._turn_events(
            run, hitl_message(run.thread_id, task_id, answer), None
        )

    def reconnect_turn(self, run: AgentRun) -> AsyncIterator[RunEvent]:
        """The rest of the turn of a run a dead process left, which announced its task,
        starting by reaching the harness again"""
        return self._reconnect(run, run.task_id, announced=run.task_id)

    async def _write_run(self, run: AgentRun, events: AsyncIterator[BaseModel]) -> None:
        """Keep the run's events and the task each TaskStarted names, and finish the
        run as they ended; a shutdown or a takeover elsewhere leaves it running"""
        try:
            last = None
            async for event in events:
                if isinstance(event, TaskStarted):
                    run.task_id = event.task_id
                    await self._repository.update_task(run.id, event.task_id)
                await self._repository.create_event(
                    run.id, event.model_dump(mode="json")
                )
                last = event
            match last:
                case Completed():
                    status = AgentRunStatus.COMPLETED
                case Cancelled():
                    status = AgentRunStatus.CANCELLED
                case Failed() | None:
                    status = AgentRunStatus.FAILED
                case _:
                    status = AgentRunStatus.INPUT_REQUIRED
        except HarnessGivenUp:
            status = AgentRunStatus.ABANDONED
        except RunLost:
            logger.warning("run_lost", run_id=run.id)
            return
        except Exception:
            logger.exception("run_failed", run_id=run.id)
            status = AgentRunStatus.FAILED
        finally:
            self._coordinator.unclaim(run.id)
        with suppress(RunLost):
            await self._repository.update_status(run.id, status, run.task_id)
            if run.task_id:
                await self._tools.delete_task_results(run.task_id)

    async def _read(self, run_id: str, after: int) -> AsyncIterator[str]:
        """The run's events after the first `after` as server-sent events with run:seq
        ids, then each new one until it ends"""
        seq = after
        async for data in self._repository.list_events(run_id, after):
            seq += 1
            yield format_sse_event(
                data_str=to_json(data).decode(),
                id=f"{run_id}:{seq}",
                retry=self._settings.stream_retry_ms if seq == 1 else None,
            ).decode()

    def write_in_background(
        self, run: AgentRun, events: AsyncIterator[BaseModel]
    ) -> None:
        """Keep the run's events in a task of their own, which the coordinator owns"""
        self._coordinator.claim(
            run.id, asyncio.create_task(self._write_run(run, events))
        )

    def stream(
        self, run: AgentRun, events: AsyncIterator[BaseModel]
    ) -> AsyncIterator[str]:
        """Keep the run's events in the background and return them as server-sent
        events"""
        self.write_in_background(run, events)
        return self._read(run.id, 0)

    async def reconnect_stream(
        self, thread_id: str, last_event_id: str | None
    ) -> AsyncIterator[str]:
        """Stream thread_id's run after the Last-Event-ID the client last saw; NotFound
        when there is none to stream or the id is another run's"""
        run = await self._repository.get_replayable_run(thread_id)
        if run is None:
            raise NotFound("There is no reply to resume")
        if not last_event_id:
            return self._read(run.id, 0)
        seen_run_id, _, seq = last_event_id.partition(":")
        if seen_run_id != run.id or not seq.isdigit():
            raise NotFound("There is no reply to resume")
        return self._read(
            run.id, min(int(seq), await self._repository.count_events(run.id))
        )


__all__ = ["AgentRunner"]
