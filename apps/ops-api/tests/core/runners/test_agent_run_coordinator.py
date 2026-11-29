import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.clients.ezcareer import Completed, TaskStarted
from src.core.config import EzcareerSettings
from src.core.runners import (
    AgentRun,
    AgentRunCoordinator,
    AgentRunStatus,
    AgentToolResult,
    PostgresRunEventLog,
    RunRepository,
)
from src.db.session import create_session_factory
from tests.conftest import sqlite_event_log
from tests.core.conftest import DATABASE_URL, postgres_event_log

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
        """A turn whose task never ends, noting when its writer stops following it"""
        self.stopped = False

    async def events(self) -> AsyncIterator[BaseModel]:
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped = True
        yield Completed(reply="never")


def _ignore(run: AgentRun) -> None:
    """Takes over nothing"""


async def test_closing_hands_each_running_turn_over_unfinished(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = AgentRunCoordinator(
        factory, sqlite_event_log(factory, SETTINGS), SETTINGS
    )
    run = await _create(factory, coordinator.owner)
    turn = _Hangs()
    coordinator.start(run, turn.events())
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
    log = sqlite_event_log(factory, SETTINGS)
    coordinator = AgentRunCoordinator(factory, log, SETTINGS)
    run = await _create(factory, coordinator.owner)

    async def events() -> AsyncIterator[BaseModel]:
        yield Completed(reply="Done.")

    coordinator.start(run, events())
    await coordinator.aclose()
    await asyncio.sleep(0.05)

    assert await log.get_last(run.id) is None
    assert (await _owner_and_status(factory, run.id))[1] == AgentRunStatus.RUNNING


async def test_closing_waits_for_a_run_still_saving_its_end(
    factory: async_sessionmaker[AsyncSession],
):
    ended: list[str] = []

    class _SlowEnd(PostgresRunEventLog):
        async def _listen(self) -> None:
            """Listen for nothing, as SQLite has no LISTEN"""

        async def end(self, run_id: str) -> None:
            await super().end(run_id)
            await asyncio.sleep(0.2)
            ended.append(run_id)

    log = _SlowEnd(factory, SETTINGS)
    coordinator = AgentRunCoordinator(factory, log, SETTINGS)
    run = await _create(factory, coordinator.owner)

    async def events() -> AsyncIterator[BaseModel]:
        yield Completed(reply="Done.")

    coordinator.start(run, events())
    [event async for event in log.read(run.id, 0)]

    await coordinator.aclose()

    assert ended == [run.id]


async def test_a_run_another_process_took_over_stops_here_without_finishing(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = AgentRunCoordinator(
        factory, sqlite_event_log(factory, SETTINGS), SETTINGS
    )
    run = await _create(factory, coordinator.owner)
    turn = _Hangs()
    coordinator.start(run, turn.events())
    coordinating = asyncio.create_task(coordinator.run(_ignore))
    await asyncio.sleep(0.05)
    assert not turn.stopped

    await _take_over(factory, run.id)
    await asyncio.sleep(0.05)

    assert turn.stopped
    assert await _owner_and_status(factory, run.id) == (
        "elsewhere",
        AgentRunStatus.RUNNING,
    )
    coordinating.cancel()
    await coordinator.aclose()


async def test_a_task_refused_as_taken_over_stops_the_run_here_without_finishing(
    factory: async_sessionmaker[AsyncSession],
):
    log = sqlite_event_log(factory, SETTINGS)
    coordinator = AgentRunCoordinator(factory, log, SETTINGS)
    run = await _create(factory, coordinator.owner)

    async def events() -> AsyncIterator[BaseModel]:
        await _take_over(factory, run.id)
        yield TaskStarted(task_id="task-1")
        yield Completed(reply="Done.")

    coordinator.start(run, events())
    await asyncio.sleep(0.05)

    assert await log.get_last(run.id) is None
    assert await _owner_and_status(factory, run.id) == (
        "elsewhere",
        AgentRunStatus.RUNNING,
    )
    await coordinator.aclose()


async def test_a_writer_whose_run_was_taken_over_keeps_its_task_results(
    factory: async_sessionmaker[AsyncSession],
):
    coordinator = AgentRunCoordinator(
        factory, sqlite_event_log(factory, SETTINGS), SETTINGS
    )
    run = await _create(factory, coordinator.owner)
    taken_over = asyncio.Event()

    async def events() -> AsyncIterator[BaseModel]:
        yield TaskStarted(task_id="task-1")
        await taken_over.wait()
        yield Completed(reply="Done.")

    coordinator.start(run, events())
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
async def test_a_sweep_hands_each_run_of_a_dead_process_to_take_over(
    engine: AsyncEngine, postgres_user: UUID
):
    sessions = create_session_factory(engine)
    log = postgres_event_log(engine, SETTINGS)
    coordinator = AgentRunCoordinator(sessions, log, SETTINGS)
    run = await _create(sessions, "dead", postgres_user)
    taken: list[str] = []
    await coordinator.sweep(lambda run: taken.append(run.id))
    async with sessions() as session, session.begin():
        await RunRepository(session).update_heartbeats(
            "dead", behind=timedelta(hours=1)
        )

    await coordinator.sweep(lambda run: taken.append(run.id))

    assert taken == [run.id]
    assert await _owner_and_status(sessions, run.id) == (
        coordinator.owner,
        AgentRunStatus.RUNNING,
    )
    await log.aclose()
