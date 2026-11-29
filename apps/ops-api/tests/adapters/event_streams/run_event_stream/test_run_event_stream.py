import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.adapters.event_streams import RunEventStream, ValkeyRunEventStream
from src.core.config import EzcareerSettings
from src.core.runners import (
    AgentRun,
    AgentRunCoordinator,
    AgentRunner,
    AgentRunStatus,
    RunRepository,
)
from src.db.session import create_session_factory
from tests.adapters.event_streams.run_event_stream.conftest import (
    VALKEY_URL,
    needs_valkey,
)
from tests.core.conftest import needs_postgres, postgres_event_stream

SETTINGS = EzcareerSettings(run_poll_seconds=30)
"""Readers poll too rarely for a test to pass on polling alone"""


@pytest.fixture(
    params=[
        pytest.param("postgres", marks=needs_postgres),
        pytest.param("valkey", marks=needs_valkey),
    ]
)
def postgres_engine(request: pytest.FixtureRequest) -> AsyncEngine | None:
    """The test database's engine when Postgres's stream is under test; None for
    Valkey's"""
    return request.getfixturevalue("engine") if request.param == "postgres" else None


@pytest.fixture
def sessions(
    postgres_engine: AsyncEngine | None, request: pytest.FixtureRequest
) -> async_sessionmaker[AsyncSession]:
    """Sessions on the test database for Postgres's stream, else on SQLite"""
    if postgres_engine is not None:
        return create_session_factory(postgres_engine)
    return request.getfixturevalue("factory")


@pytest.fixture
def user_id(
    postgres_engine: AsyncEngine | None, request: pytest.FixtureRequest
) -> UUID:
    """The user whose runs the test starts"""
    if postgres_engine is not None:
        return request.getfixturevalue("postgres_user")
    return uuid4()


@pytest.fixture
async def open_stream(
    postgres_engine: AsyncEngine | None,
) -> AsyncIterator[Callable[[], RunEventStream]]:
    """Opens one more process's event stream under test, each closed after the
    test"""
    opened: list[RunEventStream] = []

    def open_one() -> RunEventStream:
        """A new process's event stream"""
        opened.append(
            postgres_event_stream(postgres_engine, SETTINGS)
            if postgres_engine is not None
            else ValkeyRunEventStream(VALKEY_URL, SETTINGS)
        )
        return opened[-1]

    yield open_one
    for stream in opened:
        await stream.aclose()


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
    sessions: async_sessionmaker[AsyncSession], stream: RunEventStream, run_id: str
) -> None:
    """Save the run's end, then end it in the stream"""
    async with sessions() as session, session.begin():
        await RunRepository(session).update_status(
            run_id, "owner", AgentRunStatus.COMPLETED, None
        )
    await stream.end(run_id)


async def _read(
    sessions: async_sessionmaker[AsyncSession],
    stream: RunEventStream,
    run_id: str,
    after: int = 0,
) -> list[tuple[int, dict[str, Any]]]:
    """Every event the stream reads for the run after seq `after` until the run is
    no longer running"""
    read: list[tuple[int, dict[str, Any]]] = []
    while True:
        async with sessions() as session:
            run = await RunRepository(session).get_run(run_id)
        running = run is not None and run.status == AgentRunStatus.RUNNING
        events = await stream.read(
            run_id, after, SETTINGS.run_poll_seconds if running else 0
        )
        read += events
        after = events[-1][0] if events else after
        if not running:
            return read


async def test_events_are_numbered_in_order_and_read_from_any_point(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    stream = open_stream()
    run_id = await _start(sessions, user_id)
    empty = await _start(sessions, user_id)
    for n in (1, 2, 3):
        await stream.append(run_id, {"n": n})
    await _end(sessions, stream, run_id)
    await stream.append(run_id, {"n": 4})

    assert await _read(sessions, stream, run_id) == [
        (1, {"n": 1}),
        (2, {"n": 2}),
        (3, {"n": 3}),
    ]
    assert await _read(sessions, stream, run_id, 2) == [(3, {"n": 3})]
    assert await _read(sessions, stream, run_id, 9) == []
    assert await stream.get_last(run_id) == {"n": 3}
    assert await stream.get_last(empty) is None


async def test_the_last_event_with_a_status_is_found(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    stream = open_stream()
    run_id = await _start(sessions, user_id)
    for event in (
        {"status": "started", "task_id": "task-1"},
        {"status": "text"},
        {"status": "started", "task_id": "task-2"},
        {"status": "text"},
    ):
        await stream.append(run_id, event)

    assert await stream.get_last(run_id, "started") == {
        "status": "started",
        "task_id": "task-2",
    }
    assert await stream.get_last(run_id) == {"status": "text"}
    assert await stream.get_last(run_id, "completed") is None


async def test_a_reader_follows_new_events_until_the_run_ends(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    stream = open_stream()
    run_id = await _start(sessions, user_id)
    reading = asyncio.create_task(_read(sessions, stream, run_id))
    await asyncio.sleep(0.3)

    await stream.append(run_id, {"n": 1})
    await asyncio.sleep(0.1)
    await stream.append(run_id, {"n": 2})
    await _end(sessions, stream, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [
        (1, {"n": 1}),
        (2, {"n": 2}),
    ]


async def test_a_reader_past_the_last_event_gets_the_next_one(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    stream = open_stream()
    run_id = await _start(sessions, user_id)
    await stream.append(run_id, {"n": 1})
    reading = asyncio.create_task(_read(sessions, stream, run_id, 9))
    await asyncio.sleep(0.3)

    await stream.append(run_id, {"n": 2})
    await _end(sessions, stream, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [(2, {"n": 2})]


async def test_a_reader_in_another_process_is_woken_by_each_event_and_the_end(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    appender, reader = open_stream(), open_stream()
    run_id = await _start(sessions, user_id)
    reading = asyncio.create_task(_read(sessions, reader, run_id))
    await asyncio.sleep(0.3)

    await appender.append(run_id, {"n": 1})
    await asyncio.sleep(0.3)
    await appender.append(run_id, {"n": 2})
    await _end(sessions, appender, run_id)

    assert await asyncio.wait_for(reading, timeout=2) == [
        (1, {"n": 1}),
        (2, {"n": 2}),
    ]


async def test_a_runs_events_are_kept_after_its_end_until_the_next_run_replaces_it(
    open_stream: Callable[[], RunEventStream],
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
):
    stream = open_stream()
    coordinator = AgentRunCoordinator(
        sessions, stream, cast(AgentRunner, None), SETTINGS
    )
    thread_id = uuid4().hex
    ended = await coordinator.register_run(user_id, thread_id, "agent", None)
    await stream.append(ended.id, {"status": "input-required"})
    await coordinator.fail_run(ended)
    kept = await stream.get_last(ended.id)

    await coordinator.register_run(user_id, thread_id, "agent", None)

    assert kept == {"status": "input-required"}
    assert await stream.get_last(ended.id) is None
    assert await stream.read(ended.id, 0, 0) == []
