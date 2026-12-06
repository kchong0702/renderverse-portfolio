import asyncio
from contextlib import aclosing
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.adapters.event_streams import PostgresRunEventStream
from src.core.config import EzcareerSettings
from src.core.runners import AgentRun, AgentRunStatus, RunRepository
from src.db.session import create_session_factory
from tests.core.conftest import DATABASE_URL, postgres_event_stream

SETTINGS = EzcareerSettings(run_poll_seconds=30)
"""Readers poll too rarely for a test to pass on polling alone"""


async def _listeners(engine: AsyncEngine) -> int:
    """How many connections to the test database listen"""
    async with engine.connect() as connection:
        return await connection.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND query LIKE 'LISTEN%'"
            )
        )


async def _start(engine: AsyncEngine, user_id: UUID) -> str:
    """A running run's id"""
    async with create_session_factory(engine)() as session, session.begin():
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
    engine: AsyncEngine, stream: PostgresRunEventStream, run_id: str
) -> None:
    """Save the run's end, then end it in the stream"""
    async with create_session_factory(engine)() as session, session.begin():
        await RunRepository(session).update_status(
            run_id, "owner", AgentRunStatus.COMPLETED, None
        )
    await stream.end(run_id)


@pytest.mark.postgres
@pytest.mark.skipif(not DATABASE_URL, reason="OPS_API_TEST_DATABASE_URL is not set")
async def test_the_first_waiting_read_starts_listening(
    engine: AsyncEngine, postgres_user: UUID
):
    async with aclosing(postgres_event_stream(engine, SETTINGS)) as stream:
        run_id = await _start(engine, postgres_user)
        await _end(engine, stream, run_id)
        before = await _listeners(engine)

        await stream.read(run_id, 0, 0.1)
        await asyncio.sleep(0.3)

        assert (before, await _listeners(engine)) == (0, 1)


@pytest.mark.postgres
@pytest.mark.skipif(not DATABASE_URL, reason="OPS_API_TEST_DATABASE_URL is not set")
async def test_a_reader_listens_again_after_its_connection_drops(
    engine: AsyncEngine, postgres_user: UUID
):
    async with (
        aclosing(postgres_event_stream(engine, SETTINGS)) as appender,
        aclosing(postgres_event_stream(engine, SETTINGS)) as reader,
    ):
        first = await _start(engine, postgres_user)
        await _end(engine, appender, first)
        await reader.read(first, 0, 0.1)
        await asyncio.sleep(0.3)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND query LIKE 'LISTEN%'"
                )
            )
        await asyncio.sleep(0.3)

        run_id = await _start(engine, postgres_user)
        reading = asyncio.create_task(
            asyncio.wait_for(reader.read(run_id, 0, 30), timeout=2)
        )
        await asyncio.sleep(0.3)
        await appender.append(run_id, {"n": 1})

        assert await reading == [(1, {"n": 1})]
        await _end(engine, appender, run_id)


async def test_a_dropped_listener_keeps_trying_until_postgres_takes_it_again(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
):
    stream = PostgresRunEventStream(
        factory,
        EzcareerSettings(
            reconnect_initial_wait_seconds=0, reconnect_max_wait_seconds=0
        ),
        "",
    )
    attempts: list[int] = []

    async def listen() -> None:
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise ConnectionRefusedError("the database system is starting up")

    monkeypatch.setattr(stream, "_listen", listen)
    stream._dropped(None)
    await stream._listening

    assert len(attempts) == 3
