import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from valkey.asyncio import Valkey

from src.adapters.event_streams import ValkeyRunEventStream
from src.clients.ezcareer import EzcareerClient
from src.core.config import EzcareerSettings
from src.core.runners import (
    AgentRun,
    AgentRunner,
    AgentRunStatus,
    RunRepository,
    ToolExecutor,
)
from tests.adapters.event_streams.run_event_stream.conftest import (
    VALKEY_URL,
    needs_valkey,
)

pytestmark = needs_valkey


@pytest.fixture
async def open_stream() -> AsyncIterator[Callable[[], ValkeyRunEventStream]]:
    """Opens one more process's Valkey stream, each closed after the test"""
    opened: list[ValkeyRunEventStream] = []

    def open_one() -> ValkeyRunEventStream:
        """A new process's stream"""
        opened.append(ValkeyRunEventStream(VALKEY_URL, EzcareerSettings()))
        return opened[-1]

    yield open_one
    for stream in opened:
        await stream.aclose()


async def test_appends_at_once_from_two_processes_are_numbered_without_gaps(
    open_stream: Callable[[], ValkeyRunEventStream],
):
    first, second = open_stream(), open_stream()
    run_id = uuid4().hex

    await asyncio.gather(
        *((first if n % 2 else second).append(run_id, {"n": n}) for n in range(1, 51))
    )

    events = await first.read(run_id, 0, 0)
    assert [seq for seq, _ in events] == list(range(1, 51))
    assert sorted(data["n"] for _, data in events) == list(range(1, 51))


async def test_an_append_after_the_end_is_dropped(
    open_stream: Callable[[], ValkeyRunEventStream],
):
    stream = open_stream()
    run_id = uuid4().hex
    await stream.append(run_id, {"n": 1})
    await stream.end(run_id)

    await stream.append(run_id, {"n": 2})

    assert await stream.read(run_id, 0, 0) == [(1, {"n": 1})]
    assert await stream.get_last(run_id) == {"n": 1}


async def test_a_reader_in_another_process_is_woken_by_an_append_and_the_end(
    open_stream: Callable[[], ValkeyRunEventStream],
):
    appender, reader = open_stream(), open_stream()
    run_id = uuid4().hex
    reading = asyncio.create_task(reader.read(run_id, 0, 30))
    await asyncio.sleep(0.2)

    await appender.append(run_id, {"n": 1})
    assert await asyncio.wait_for(reading, timeout=2) == [(1, {"n": 1})]

    reading = asyncio.create_task(reader.read(run_id, 1, 30))
    await asyncio.sleep(0.2)
    await appender.end(run_id)
    assert await asyncio.wait_for(reading, timeout=2) == []
    assert await asyncio.wait_for(reader.read(run_id, 1, 30), timeout=2) == []


async def test_a_reader_waits_past_the_clients_default_five_second_socket_timeout(
    open_stream: Callable[[], ValkeyRunEventStream],
):
    appender, reader = open_stream(), open_stream()
    run_id = uuid4().hex
    reading = asyncio.create_task(reader.read(run_id, 0, 30))
    await asyncio.sleep(6)

    await appender.append(run_id, {"n": 1})

    assert await asyncio.wait_for(reading, timeout=2) == [(1, {"n": 1})]


async def test_a_paused_runs_events_never_expire_and_are_kept_until_deleted(
    open_stream: Callable[[], ValkeyRunEventStream],
):
    stream = open_stream()
    run_id = uuid4().hex
    keys = [f"run:{{{run_id}}}:{name}" for name in ("events", "seq", "ended")]
    await stream.append(run_id, {"status": "input-required"})
    client = Valkey.from_url(VALKEY_URL)

    await stream.end(run_id)

    assert [await client.pttl(key) for key in keys] == [-1, -1, -1]
    assert await stream.get_last(run_id) == {"status": "input-required"}
    await stream.delete(run_id)
    assert await client.exists(*keys) == 0
    assert await stream.get_last(run_id) is None
    await client.aclose()


async def test_a_reader_of_a_run_saved_as_ended_but_never_ended_here_stops(
    open_stream: Callable[[], ValkeyRunEventStream],
    factory: async_sessionmaker[AsyncSession],
):
    stream = open_stream()
    async with factory() as session, session.begin():
        run = await RunRepository(session).create(
            AgentRun(
                id=uuid4().hex[:16],
                user_id=uuid4(),
                thread_id="chat-1",
                agent="agent",
                status=AgentRunStatus.RUNNING,
                owner="owner",
                heartbeat_at=func.now(),
            )
        )
    await stream.append(run.id, {"n": 1})
    async with factory() as session, session.begin():
        await RunRepository(session).update_status(
            run.id, "owner", AgentRunStatus.COMPLETED, None
        )
    runner = AgentRunner(
        cast(EzcareerClient, None),
        cast(ToolExecutor, None),
        factory,
        stream,
        EzcareerSettings(run_poll_seconds=0.2),
        cast(Any, None),
    )

    reading = await runner.reconnect_stream("chat-1", f"{run.id}:1")

    async with asyncio.timeout(2):
        assert [event async for event in reading] == []
