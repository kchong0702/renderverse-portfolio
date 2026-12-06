import asyncio
from datetime import timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.adapters.event_streams import PostgresRunEventStream, RunEventStream
from src.clients.ezcareer import Completed, Message
from src.core.config import EzcareerSettings
from src.core.runners import (
    AgentRun,
    AgentRunCoordinator,
    AgentRunner,
    AgentRunStatus,
    AgentToolResult,
    RunRepository,
)
from src.db.session import create_session_factory
from tests.conftest import sqlite_event_stream
from tests.core.conftest import DATABASE_URL, postgres_event_stream

SETTINGS = EzcareerSettings(heartbeat_seconds=0.01, sweep_seconds=0.01)


async def _create(
    sessions: async_sessionmaker[AsyncSession],
    owner: str,
    user_id: UUID | None = None,
) -> AgentRun:
    """A running run of owner's on chat-1, beating now"""
    async with sessions() as session, session.begin():
        return await RunRepository(session).create(
            AgentRun(
                id=uuid4().hex[:16],
                user_id=user_id or uuid4(),
                thread_id="chat-1",
                agent="agent",
                status=AgentRunStatus.RUNNING,
                owner=owner,
                heartbeat_at=func.now(),
            )
        )


async def _owner_and_status(
    sessions: async_sessionmaker[AsyncSession], run_id: str
) -> tuple[str | None, AgentRunStatus]:
    """Which process owns the run and its status"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(AgentRun.owner, AgentRun.status).where(AgentRun.id == run_id)
            )
        ).one()
    return row.owner, row.status


async def _take_over(sessions: async_sessionmaker[AsyncSession], run_id: str) -> None:
    """Give the run to another process, as its sweep does"""
    async with sessions() as session, session.begin():
        await session.execute(
            update(AgentRun).where(AgentRun.id == run_id).values(owner="elsewhere")
        )


class _Hangs:
    def __init__(self):
        """A run that never ends, noting when it is stopped, and each run taken over,
        which hangs too"""
        self.stopped = False
        self.taken: list[str] = []

    async def run(
        self, agent_run: AgentRun, message: Message | None = None
    ) -> tuple[AgentRunStatus, str | None]:
        """Note a taken-over run, then hang until cancelled, noting the stop"""
        if message is None:
            self.taken.append(agent_run.id)
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped = True
        return AgentRunStatus.COMPLETED, None


def _coordinator(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    runner: object = None,
) -> AgentRunCoordinator:
    """A coordinator taking runs over with runner"""
    return AgentRunCoordinator(
        sessions, event_stream, cast(AgentRunner, runner), SETTINGS
    )


async def _completes(
    event_stream: RunEventStream, agent_run: AgentRun
) -> tuple[AgentRunStatus, str | None]:
    """A run that keeps its one event and completes"""
    await event_stream.append(
        agent_run.id, Completed(reply="Done.").model_dump(mode="json")
    )
    return AgentRunStatus.COMPLETED, None


async def test_closing_hands_each_running_turn_over_unfinished(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = _coordinator(factory, sqlite_event_stream(factory, SETTINGS))
    run = await _create(factory, coordinator.owner)
    turn = _Hangs()
    coordinator.supervise(run, asyncio.create_task(turn.run(run)))
    await asyncio.sleep(0.05)

    await coordinator.aclose()

    assert turn.stopped
    assert await _owner_and_status(factory, run.id) == (
        coordinator.owner,
        AgentRunStatus.RUNNING,
    )


async def test_closing_right_after_a_turn_starts_hands_it_over_unwritten(
    factory: async_sessionmaker[AsyncSession],
):
    event_stream = sqlite_event_stream(factory, SETTINGS)
    coordinator = _coordinator(factory, event_stream)
    run = await _create(factory, coordinator.owner)

    coordinator.supervise(run, asyncio.create_task(_completes(event_stream, run)))
    await coordinator.aclose()
    await asyncio.sleep(0.05)

    assert await event_stream.get_last(run.id) is None
    assert (await _owner_and_status(factory, run.id))[1] == AgentRunStatus.RUNNING


async def test_closing_waits_for_a_run_still_saving_its_end(
    factory: async_sessionmaker[AsyncSession],
):
    ended: list[str] = []

    class _SlowEnd(PostgresRunEventStream):
        async def _listen(self) -> None:
            """Listen for nothing, as SQLite has no LISTEN"""

        async def end(self, run_id: str) -> None:
            await super().end(run_id)
            await asyncio.sleep(0.2)
            ended.append(run_id)

    event_stream = _SlowEnd(factory, SETTINGS, "")
    coordinator = _coordinator(factory, event_stream)
    run = await _create(factory, coordinator.owner)

    coordinator.supervise(run, asyncio.create_task(_completes(event_stream, run)))
    while (await _owner_and_status(factory, run.id))[1] == AgentRunStatus.RUNNING:
        await asyncio.sleep(0.01)

    await coordinator.aclose()

    assert ended == [run.id]


async def test_a_run_another_process_took_over_stops_here_without_finishing(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = _coordinator(factory, sqlite_event_stream(factory, SETTINGS))
    run = await _create(factory, coordinator.owner)
    turn = _Hangs()
    coordinator.supervise(run, asyncio.create_task(turn.run(run)))
    coordinator.start()
    await asyncio.sleep(0.05)
    assert not turn.stopped

    await _take_over(factory, run.id)
    await asyncio.sleep(0.05)

    assert turn.stopped
    assert await _owner_and_status(factory, run.id) == (
        "elsewhere",
        AgentRunStatus.RUNNING,
    )
    await coordinator.aclose()


async def test_a_run_lost_before_it_ends_keeps_its_task_results(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = _coordinator(factory, sqlite_event_stream(factory, SETTINGS))
    run = await _create(factory, coordinator.owner)
    taken_over = asyncio.Event()

    async def completes() -> tuple[AgentRunStatus, str | None]:
        await taken_over.wait()
        return AgentRunStatus.COMPLETED, "task-1"

    coordinator.supervise(run, asyncio.create_task(completes()))
    await asyncio.sleep(0.05)
    async with factory() as session, session.begin():
        session.add(
            AgentToolResult(
                user_id=run.user_id,
                interrupt_id="i-1",
                task_id="task-1",
                tool="shelf",
                result={},
            )
        )
    await _take_over(factory, run.id)
    taken_over.set()
    await asyncio.sleep(0.05)

    assert await _owner_and_status(factory, run.id) == (
        "elsewhere",
        AgentRunStatus.RUNNING,
    )
    async with factory() as session:
        assert await session.get(AgentToolResult, "i-1") is not None
    await coordinator.aclose()


@pytest.mark.postgres
@pytest.mark.skipif(not DATABASE_URL, reason="OPS_API_TEST_DATABASE_URL is not set")
async def test_a_sweep_carries_each_run_of_a_dead_process_on_here(
    engine: AsyncEngine, postgres_user: UUID
):
    sessions = create_session_factory(engine)
    event_stream = postgres_event_stream(engine, SETTINGS)
    runner = _Hangs()
    coordinator = _coordinator(sessions, event_stream, runner)
    run = await _create(sessions, "dead", postgres_user)
    await coordinator.sweep()
    async with sessions() as session, session.begin():
        await RunRepository(session).update_heartbeats(
            "dead", behind=timedelta(hours=1)
        )

    await coordinator.sweep()
    await asyncio.sleep(0.05)

    assert runner.taken == [run.id]
    assert await _owner_and_status(sessions, run.id) == (
        coordinator.owner,
        AgentRunStatus.RUNNING,
    )
    await coordinator.aclose()
    await event_stream.aclose()
