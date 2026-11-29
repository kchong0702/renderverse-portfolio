import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

import pytest
from fastapi.sse import format_sse_event
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.app.actor import set_actor, user_actor
from src.clients.ezcareer import (
    Completed,
    EzcareerClient,
    Message,
    MessageMetadata,
    RunEvent,
    TaskStatus,
    new_message,
)
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict
from src.core.runners import (
    AgentRun,
    AgentRunCoordinator,
    AgentRunner,
    AgentRunStatus,
    RunRepository,
    ToolExecutor,
)
from src.core.runners.models import AgentEvent
from src.db.base import utcnow
from src.db.session import create_session_factory
from tests.core.conftest import needs_postgres, postgres_event_log

SENT = MessageMetadata(created_at=utcnow(), timezone="UTC")

QUIET = EzcareerSettings(
    heartbeat_seconds=0.1,
    dead_after_seconds=0.5,
    sweep_seconds=0.1,
    reconnect_initial_wait_seconds=0.01,
    reconnect_max_wait_seconds=0.02,
)
"""A run's owner counts as dead after half a second without a heartbeat"""

pytestmark = needs_postgres


class _Input(BaseModel):
    pass


class _TakesOver:
    def __init__(self):
        """Notes each run a sweep carries on, then follows it until shutdown"""
        self.taken: list[str] = []

    async def run(
        self, agent_run: AgentRun, message: Message | None
    ) -> tuple[AgentRunStatus, str | None]:
        """Note the run taken over, then follow it until shutdown"""
        self.taken.append(agent_run.id)
        await asyncio.Event().wait()
        return AgentRunStatus.COMPLETED, None


class _Quiet:
    def __init__(self):
        """Starts a task and follows it until ops-api stops following"""
        self.stopped = False

    async def submit(self, *args: object) -> str:
        return "task-1"

    async def subscribe(self, *args: object) -> AsyncIterator[RunEvent]:
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped = True
        yield Completed(reply="never")


def _as_is(
    sessions: async_sessionmaker[AsyncSession],
    runner: AgentRunner,
    run: AgentRun,
    events: AsyncIterator[RunEvent],
) -> AsyncIterator[BaseModel]:
    return events


@asynccontextmanager
async def _process(
    engine: AsyncEngine,
    settings: EzcareerSettings,
    harness: object = None,
    takes_over: object = None,
) -> AsyncIterator[tuple[AgentRunner, AgentRunCoordinator]]:
    """One more ops-api process's runner and coordinator, on an event log of its own,
    closed after; the coordinator takes runs over with takes_over if given"""
    sessions = create_session_factory(engine)
    log = postgres_event_log(engine, settings)
    runner = AgentRunner(
        cast(EzcareerClient, harness),
        ToolExecutor([], sessions),
        sessions,
        log,
        settings,
        _as_is,
    )
    coordinator = AgentRunCoordinator(
        sessions, log, cast(AgentRunner, takes_over or runner), settings
    )
    try:
        yield runner, coordinator
    finally:
        await coordinator.aclose()
        await log.aclose()


async def _start_turn(
    runner: AgentRunner, coordinator: AgentRunCoordinator, user_id: UUID
) -> AsyncIterator[str]:
    """Start a career-director turn on chat-1 saying Hi"""
    agent_run = await coordinator.register_run(
        user_id, "chat-1", "career-director", None
    )
    coordinator.supervise(
        agent_run,
        asyncio.create_task(
            runner.run(agent_run, new_message("chat-1", "m-1", "Hi", _Input(), SENT))
        ),
    )
    return runner.stream(agent_run.id)


async def _collect(events: AsyncIterator[str]) -> list[str]:
    """Every server-sent event of the stream, to its end"""
    return [event async for event in events]


def _statuses(events: list[str]) -> list[str]:
    """The status of each server-sent event"""
    return [e.split('"status":"')[1].split('"')[0] for e in events]


async def test_a_run_whose_owner_went_quiet_stays_the_threads_current_run(
    engine: AsyncEngine, postgres_user: UUID
):
    log = postgres_event_log(engine, QUIET)
    taking = _TakesOver()
    async with _process(engine, QUIET, takes_over=taking) as (runner, coordinator):
        run = await coordinator.register_run(postgres_user, "chat-1", "agent", None)
        await log.append(run.id, {"n": 1})
        await asyncio.sleep(0.7)

        await coordinator.sweep()
        await asyncio.sleep(0.05)

        assert taking.taken == []
        with pytest.raises(Conflict):
            await coordinator.register_run(postgres_user, "chat-1", "agent", None)
        reading = asyncio.create_task(
            _collect(await runner.reconnect_stream("chat-1", None))
        )
        await asyncio.sleep(0.3)
        assert not reading.done()

        async with create_session_factory(engine)() as session, session.begin():
            await RunRepository(session).update_status(
                run.id, coordinator.owner, AgentRunStatus.COMPLETED, None
            )
        await log.end(run.id)
        assert await asyncio.wait_for(reading, timeout=2) == [
            format_sse_event(
                data_str='{"n":1}', id=f"{run.id}:1", retry=QUIET.stream_retry_ms
            ).decode()
        ]
    await log.aclose()


async def test_two_processes_starting_the_same_chat_at_once_run_one_turn(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    async with (
        _process(engine, settings) as (_, first),
        _process(engine, settings) as (_, second),
    ):
        results = await asyncio.gather(
            first.register_run(postgres_user, "chat-1", "agent", None),
            second.register_run(postgres_user, "chat-1", "agent", None),
            return_exceptions=True,
        )

    assert sorted(type(result).__name__ for result in results) == [
        "AgentRun",
        "Conflict",
    ]


async def test_a_run_keeps_its_agent_task_status_and_events_as_its_user(
    engine: AsyncEngine, postgres_user: UUID
):
    class _Harness:
        async def submit(self, *args: object) -> str:
            """The task the message started"""
            return "task-1"

        async def subscribe(self, *args: object) -> AsyncIterator[RunEvent]:
            """A task that completes"""
            yield Completed(reply="Done.")

    set_actor(user_actor(postgres_user))
    factory = create_session_factory(engine)
    async with _process(engine, EzcareerSettings(), _Harness()) as (
        runner,
        coordinator,
    ):
        await _collect(await _start_turn(runner, coordinator, postgres_user))

    async with factory() as session:
        run = await session.scalar(
            select(AgentRun).where(AgentRun.thread_id == "chat-1")
        )
        stored = (
            await session.scalars(select(AgentEvent).order_by(AgentEvent.seq))
        ).all()
    assert run is not None
    assert (run.agent, run.task_id, run.status) == (
        "career-director",
        "task-1",
        AgentRunStatus.COMPLETED,
    )
    assert [e.data for e in stored] == [
        {"status": "started", "task_id": "task-1"},
        {"status": "completed", "reply": "Done."},
    ]
    assert {run.created_by, run.updated_by, *(e.created_by for e in stored)} == {
        f"user:{postgres_user}"
    }


async def test_a_turn_whose_process_went_quiet_is_carried_on_by_another(
    engine: AsyncEngine, postgres_user: UUID
):
    class _Done:
        def __init__(self):
            """Finds the task completed, noting each task it is asked about"""
            self.asked: list[str | None] = []

        async def status(
            self, executable: str, task_id: str | None, *args: object
        ) -> TaskStatus:
            self.asked.append(task_id)
            return TaskStatus(
                task_id="task-1", status_events=[Completed(reply="Done.")]
            )

    set_actor(user_actor(postgres_user))
    factory = create_session_factory(engine)
    quiet, done = _Quiet(), _Done()
    async with (
        _process(engine, QUIET, quiet) as (first, first_coordinator),
        _process(engine, QUIET, done) as (second, second_coordinator),
    ):
        await _start_turn(first, first_coordinator, postgres_user)
        await asyncio.sleep(0.7)

        second_running = asyncio.create_task(second_coordinator.run())
        await asyncio.sleep(0.3)
        statuses = _statuses(
            await _collect(await second.reconnect_stream("chat-1", None))
        )
        first_running = asyncio.create_task(first_coordinator.run())
        await asyncio.sleep(0.3)
        stopped = quiet.stopped
        first_running.cancel()
        second_running.cancel()
        await asyncio.gather(first_running, second_running, return_exceptions=True)

    async with factory() as session:
        run = await session.scalar(
            select(AgentRun).where(AgentRun.thread_id == "chat-1")
        )
    assert statuses == ["started", "reconnecting", "reconnected", "completed"]
    assert done.asked == ["task-1"]
    assert stopped
    assert run is not None
    assert (run.status, run.task_id) == (AgentRunStatus.COMPLETED, "task-1")


async def test_a_run_whose_owner_beats_is_left_alone(
    engine: AsyncEngine, postgres_user: UUID
):
    taking = _TakesOver()
    async with (
        _process(engine, QUIET, takes_over=taking) as (_, first_coordinator),
        _process(engine, QUIET, takes_over=taking) as (_, second_coordinator),
    ):
        run = await first_coordinator.register_run(
            postgres_user, "chat-1", "agent", None
        )
        for _ in range(4):
            await asyncio.sleep(0.2)
            await first_coordinator.heartbeat()
            await second_coordinator.sweep()
            await first_coordinator.sweep()
        await asyncio.sleep(0.05)

        assert taking.taken == []
        async with create_session_factory(engine)() as session, session.begin():
            assert run.id in await RunRepository(session).update_heartbeats(
                first_coordinator.owner
            )


async def test_another_process_takes_over_a_quiet_run_and_its_owner_loses_it(
    engine: AsyncEngine, postgres_user: UUID
):
    sessions = create_session_factory(engine)
    taking = _TakesOver()
    async with (
        _process(engine, QUIET) as (_, first_coordinator),
        _process(engine, QUIET, takes_over=taking) as (second, second_coordinator),
    ):
        run = await first_coordinator.register_run(
            postgres_user, "chat-1", "agent", None, "task-1"
        )
        await asyncio.sleep(0.7)

        await second_coordinator.sweep()
        await asyncio.sleep(0.05)

        assert taking.taken == [run.id]
        async with sessions() as session:
            claimed = await RunRepository(session).get_thread_run("chat-1")
        assert claimed is not None
        assert (claimed.owner, claimed.task_id) == (second_coordinator.owner, "task-1")
        async with sessions() as session, session.begin():
            repository = RunRepository(session)
            assert run.id not in await repository.update_heartbeats(
                first_coordinator.owner
            )
            assert run.id in await repository.update_heartbeats(
                second_coordinator.owner
            )
            assert not await repository.update_status(
                run.id, first_coordinator.owner, AgentRunStatus.FAILED, None
            )
            assert await repository.update_status(
                run.id, second_coordinator.owner, AgentRunStatus.COMPLETED, "task-1"
            )
        assert await second.paused_task("chat-1") is None
        new = await first_coordinator.register_run(
            postgres_user, "chat-1", "agent", None
        )
        assert new.id != run.id


async def test_two_processes_sweeping_at_once_take_a_quiet_run_over_once(
    engine: AsyncEngine, postgres_user: UUID
):
    taking = _TakesOver()
    async with (
        _process(engine, QUIET) as (_, first),
        _process(engine, QUIET, takes_over=taking) as (_, second),
        _process(engine, QUIET, takes_over=taking) as (_, third),
    ):
        run = await first.register_run(postgres_user, "chat-1", "agent", None)
        await asyncio.sleep(0.7)

        await asyncio.gather(second.sweep(), third.sweep())
        await asyncio.sleep(0.05)

    assert taking.taken == [run.id]


async def test_runs_unclaimed_on_shutdown_are_taken_over_at_once(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    taking = _TakesOver()
    async with (
        _process(engine, settings) as (_, first),
        _process(engine, settings, takes_over=taking) as (_, second),
    ):
        run = await first.register_run(postgres_user, "chat-1", "agent", None)
        await second.sweep()
        await asyncio.sleep(0.05)
        assert taking.taken == []

        await first.aclose()
        await second.sweep()
        await asyncio.sleep(0.05)

        assert taking.taken == [run.id]
