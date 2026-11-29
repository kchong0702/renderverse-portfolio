import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.core.config import EzcareerSettings
from src.core.runners import AgentRun, AgentRunStatus, RunEventLog, RunRepository
from src.db.session import create_session_factory
from tests.core.conftest import needs_postgres, postgres_event_log

SETTINGS = EzcareerSettings(run_poll_seconds=30)
"""Readers poll too rarely for a test to pass on polling alone"""


@pytest.fixture(params=[pytest.param("postgres", marks=needs_postgres)])
async def open_log(
    request: pytest.FixtureRequest, engine: AsyncEngine
) -> AsyncIterator[Callable[[], RunEventLog]]:
    """Opens one more process's event log of the implementation request.param
    names, each closed after the test"""
    opened: list[RunEventLog] = []

    def open_one() -> RunEventLog:
        """A new process's event log"""
        opened.append(postgres_event_log(engine, SETTINGS))
        return opened[-1]

    yield open_one
    for log in opened:
        await log.aclose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Sessions on the test database"""
    return create_session_factory(engine)


async def _start(sessions: async_sessionmaker[AsyncSession], user_id: UUID) -> str:
    """A running run's id"""
    async with sessions() as session, session.begin():
        run = await RunRepository(session).create(
            AgentRun(
                id=uuid4().hex[:16],
                user_id=user_id,
                thread_id=uuid4().hex,
                agent="agent",
                status=AgentRunStatus.RUNNING,
                owner="owner",
                heartbeat_at=func.now(),
            )
        )
    return run.id


async def _end(
    sessions: async_sessionmaker[AsyncSession], log: RunEventLog, run_id: str
) -> None:
    """Save the run's end, as the coordinator does, then end it in the log"""
    async with sessions() as session, session.begin():
        await RunRepository(session).update_status(
            run_id, "owner", AgentRunStatus.COMPLETED, None
        )
    await log.end(run_id)


async def _read(
    log: RunEventLog, run_id: str, after: int = 0
) -> list[tuple[int, dict[str, Any]]]:
    """Every event the log reads for the run after seq `after`, to its end"""
    return [event async for event in log.read(run_id, after)]


async def test_events_are_numbered_in_order_and_read_from_any_point(
    open_log: Callable[[], RunEventLog],
    sessions: async_sessionmaker[AsyncSession],
    postgres_user: UUID,
):
    log = open_log()
    run_id = await _start(sessions, postgres_user)
    empty = await _start(sessions, postgres_user)
    for n in (1, 2, 3):
        await log.append(run_id, {"n": n})
    await _end(sessions, log, run_id)
    await log.append(run_id, {"n": 4})

    assert await _read(log, run_id) == [(1, {"n": 1}), (2, {"n": 2}), (3, {"n": 3})]
    assert await _read(log, run_id, 2) == [(3, {"n": 3})]
    assert await _read(log, run_id, 9) == []
    assert await log.get_last(run_id) == {"n": 3}
    assert await log.get_last(empty) is None


async def test_the_last_event_with_a_status_is_found(
    open_log: Callable[[], RunEventLog],
    sessions: async_sessionmaker[AsyncSession],
    postgres_user: UUID,
):
    log = open_log()
    run_id = await _start(sessions, postgres_user)
    for event in (
        {"status": "started", "task_id": "task-1"},
        {"status": "text"},
        {"status": "started", "task_id": "task-2"},
        {"status": "text"},
    ):
        await log.append(run_id, event)

    assert await log.get_last(run_id, "started") == {
        "status": "started",
        "task_id": "task-2",
    }
    assert await log.get_last(run_id) == {"status": "text"}
    assert await log.get_last(run_id, "completed") is None


async def test_a_reader_follows_new_events_until_the_run_ends(
    open_log: Callable[[], RunEventLog],
    sessions: async_sessionmaker[AsyncSession],
    postgres_user: UUID,
):
    log = open_log()
    run_id = await _start(sessions, postgres_user)
    reading = asyncio.create_task(_read(log, run_id))
    await asyncio.sleep(0.3)

    await log.append(run_id, {"n": 1})
    await asyncio.sleep(0.1)
    await log.append(run_id, {"n": 2})
    await _end(sessions, log, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [
        (1, {"n": 1}),
        (2, {"n": 2}),
    ]


async def test_a_reader_past_the_last_event_gets_the_next_one(
    open_log: Callable[[], RunEventLog],
    sessions: async_sessionmaker[AsyncSession],
    postgres_user: UUID,
):
    log = open_log()
    run_id = await _start(sessions, postgres_user)
    await log.append(run_id, {"n": 1})
    reading = asyncio.create_task(_read(log, run_id, 9))
    await asyncio.sleep(0.3)

    await log.append(run_id, {"n": 2})
    await _end(sessions, log, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [(2, {"n": 2})]


async def test_a_reader_in_another_process_is_woken_by_each_event_and_the_end(
    open_log: Callable[[], RunEventLog],
    sessions: async_sessionmaker[AsyncSession],
    postgres_user: UUID,
):
    writer, reader = open_log(), open_log()
    run_id = await _start(sessions, postgres_user)
    reading = asyncio.create_task(_read(reader, run_id))
    await asyncio.sleep(0.3)

    await writer.append(run_id, {"n": 1})
    await asyncio.sleep(0.3)
    await writer.append(run_id, {"n": 2})
    await _end(sessions, writer, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [
        (1, {"n": 1}),
        (2, {"n": 2}),
    ]
