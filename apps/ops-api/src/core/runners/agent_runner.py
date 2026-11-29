from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import timedelta
from uuid import UUID

from fastapi.sse import format_sse_event
from pydantic import BaseModel
from pydantic_core import to_json
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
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
from src.core.runners.errors import HarnessGivenUp
from src.core.runners.event_log import RunEventLog
from src.core.runners.models import AgentRun
from src.core.runners.repository import RunRepository
from src.core.runners.tools import ToolExecutor
from src.db.base import as_utc, utcnow

logger = get_logger(__name__)


class AgentRunner:
    def __init__(
        self,
        ezcareer: EzcareerClient,
        tools: ToolExecutor,
        sessions: async_sessionmaker[AsyncSession],
        event_log: RunEventLog,
        coordinator: AgentRunCoordinator,
        settings: EzcareerSettings,
        dispatch: Callable[
            [
                async_sessionmaker[AsyncSession],
                AgentRunner,
                AgentRun,
                AsyncIterator[RunEvent],
            ],
            AsyncIterator[BaseModel],
        ],
    ):
        """Run chat turns with the harness's agents, executing the tools a turn pauses
        on, and keep each run's events so any process can stream them"""
        self._ezcareer = ezcareer
        """The harness"""

        self._tools = tools
        """What executes the tools a turn pauses on"""

        self._sessions = sessions
        """Sessions for the runs, opened per call since a run outlives its request"""

        self._event_log = event_log
        """Where each run's events are kept"""

        self._coordinator = coordinator
        """What writes the runs this process owns"""

        self._settings = settings
        """The retry hint each stream starts with and how a run reaches the harness
        again"""

        self._dispatch = dispatch
        """Routes each harness event of a turn to the feature handling it and returns
        the events to keep"""

    async def _resolve_abandoned_run(
        self, thread_id: str
    ) -> tuple[AgentRun, AsyncIterator[RunEvent]] | None:
        """The run ops-api gave up following on the thread and the events its task
        completed with; None when there is none or it stopped; Conflict if it won't"""
        async with self._sessions() as session:
            run = await RunRepository(session).get_thread_run(thread_id)
        if run is None or run.status != AgentRunStatus.ABANDONED:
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
        task_id: str | None = None,
    ) -> tuple[AgentRun, tuple[AgentRun, AsyncIterator[RunEvent]] | None]:
        """A new run of the user's agent on the thread, following task_id if given,
        once its abandoned run is resolved, with that run's last events"""
        abandoned = await self._resolve_abandoned_run(thread_id)
        async with self._sessions() as session, session.begin():
            repository = RunRepository(session)
            await repository.lock_thread(thread_id)
            current = await repository.get_thread_run(thread_id)
            if current is not None and current.status == AgentRunStatus.RUNNING:
                raise Conflict("Wait for the current reply to finish")
            await repository.delete_thread_runs(thread_id)
            run = await repository.create(
                AgentRun(
                    id=secrets.token_hex(8),
                    user_id=user_id,
                    thread_id=thread_id,
                    agent=agent,
                    run_metadata=run_metadata,
                    task_id=task_id,
                    status=AgentRunStatus.RUNNING,
                    owner=self._coordinator.owner,
                    heartbeat_at=func.now(),
                )
            )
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

    async def _read(self, run_id: str, after: int) -> AsyncIterator[str]:
        """The run's events after seq `after` as server-sent events with run:seq ids,
        then each new one until it ends"""
        async for seq, data in self._event_log.read(run_id, after):
            yield format_sse_event(
                data_str=to_json(data).decode(),
                id=f"{run_id}:{seq}",
                retry=self._settings.stream_retry_ms if seq == 1 else None,
            ).decode()

    def continue_events(
        self, run: AgentRun, task_id: str, answer: Answer | Decisions
    ) -> AsyncIterator[RunEvent]:
        """The rest of a paused task's events once it has the user's answer or
        decisions, announcing the task again"""
        return self._turn_events(
            run, hitl_message(run.thread_id, task_id, answer), None
        )

    def start_turn(self, run: AgentRun, message: Message) -> AsyncIterator[str]:
        """Write the turn the user's message starts in the background and stream it"""
        self._coordinator.start(
            run,
            self._dispatch(
                self._sessions, self, run, self._turn_events(run, message, None)
            ),
        )
        return self._read(run.id, 0)

    def continue_turn(
        self, run: AgentRun, task_id: str, answer: Answer | Decisions
    ) -> AsyncIterator[str]:
        """Write the rest of the turn paused on task_id once it has the user's answer
        or decisions in the background and stream it"""
        self._coordinator.start(
            run,
            self._dispatch(
                self._sessions, self, run, self.continue_events(run, task_id, answer)
            ),
        )
        return self._read(run.id, 0)

    def take_over_turn(self, run: AgentRun) -> None:
        """Carry on the turn of a run a dead process left, which announced its task,
        starting by reaching the harness again"""
        self._coordinator.start(
            run,
            self._dispatch(
                self._sessions,
                self,
                run,
                self._reconnect(run, run.task_id, announced=run.task_id),
            ),
        )

    async def run(self) -> None:
        """Keep this process's runs alive and take over dead processes' until
        cancelled"""
        await self._coordinator.run(self.take_over_turn)

    async def fail_run(self, run: AgentRun) -> None:
        """End a run whose turn never started as failed and stop its readers"""
        async with self._sessions() as session, session.begin():
            saved = await RunRepository(session).update_status(
                run.id, self._coordinator.owner, AgentRunStatus.FAILED, None
            )
        if saved:
            await self._event_log.end(run.id)

    async def reconnect_stream(
        self, thread_id: str, last_event_id: str | None
    ) -> AsyncIterator[str]:
        """Stream thread_id's run after the Last-Event-ID the client last saw; NotFound
        when it has none, it ended over replay_ttl_seconds ago or the id is another's"""
        async with self._sessions() as session:
            run = await RunRepository(session).get_thread_run(thread_id)
        if run is None or (
            run.finished_at is not None
            and as_utc(run.finished_at)
            < utcnow() - timedelta(seconds=self._settings.replay_ttl_seconds)
        ):
            raise NotFound("There is no reply to resume")
        if not last_event_id:
            return self._read(run.id, 0)
        seen_run_id, _, seq = last_event_id.partition(":")
        if seen_run_id != run.id or not seq.isdigit():
            raise NotFound("There is no reply to resume")
        return self._read(run.id, int(seq))

    async def paused_task(self, thread_id: str) -> tuple[str, str] | None:
        """The task thread_id's run paused on and the status of its last event; None
        unless that run ended asking the user"""
        async with self._sessions() as session:
            run = await RunRepository(session).get_thread_run(thread_id)
        if (
            run is None
            or run.status != AgentRunStatus.INPUT_REQUIRED
            or run.task_id is None
        ):
            return None
        last = await self._event_log.get_last(run.id)
        return run.task_id, last["status"] if last else ""


__all__ = ["AgentRunner"]
