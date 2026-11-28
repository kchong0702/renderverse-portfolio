import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.ezcareer import ModelChoice, RunMetadata
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict
from src.core.runners import AgentRunStatus, RunRepository
from src.db.base import as_utc, utcnow
from tests.core.conftest import needs_postgres, postgres_runs

SETTINGS = EzcareerSettings(replay_ttl_seconds=60)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def backend(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def user_id(request: pytest.FixtureRequest, backend: str) -> UUID:
    return uuid4() if backend == "sqlite" else request.getfixturevalue("postgres_user")


@pytest.fixture
async def runs(
    request: pytest.FixtureRequest,
    backend: str,
    user_id: UUID,
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[RunRepository]:
    if backend == "sqlite":
        yield RunRepository(factory, SETTINGS)
        return
    async with aclosing(
        postgres_runs(request.getfixturevalue("engine"), SETTINGS)
    ) as repository:
        yield repository


async def _read(
    runs: RunRepository, run_id: str, after: int = 0
) -> list[dict[str, Any]]:
    return [data async for data in runs.list_events(run_id, after)]


async def test_a_run_is_read_back_in_order_then_ends(
    runs: RunRepository, user_id: UUID
):
    run = await runs.create_run(user_id, "chat-1", "agent", None)
    await runs.create_event(run.id, {"status": "started"})
    await runs.create_event(run.id, {"status": "completed"})
    await runs.update_status(run.id, AgentRunStatus.COMPLETED, None)

    assert await _read(runs, run.id) == [
        {"status": "started"},
        {"status": "completed"},
    ]


async def test_a_thread_takes_one_run_at_a_time(runs: RunRepository, user_id: UUID):
    first = await runs.create_run(user_id, "chat-1", "agent", None)

    with pytest.raises(Conflict):
        await runs.create_run(user_id, "chat-1", "agent", None)
    await runs.update_status(first.id, AgentRunStatus.COMPLETED, None)
    second = await runs.create_run(user_id, "chat-1", "agent", None)

    assert second.id != first.id
    replayable = await runs.get_replayable_run("chat-1")
    assert replayable is not None and replayable.id == second.id
    assert await runs.count_events(second.id) == 0


async def test_a_reader_follows_events_written_after_it_started(
    runs: RunRepository, user_id: UUID
):
    run = await runs.create_run(user_id, "chat-1", "agent", None)
    reading = asyncio.create_task(_read(runs, run.id))
    await asyncio.sleep(0.2)

    await runs.create_event(run.id, {"n": 1})
    await runs.update_status(run.id, AgentRunStatus.COMPLETED, None)

    assert await asyncio.wait_for(reading, timeout=3) == [{"n": 1}]


async def test_the_latest_run_counts_its_events_and_reads_on_from_any_point(
    runs: RunRepository, user_id: UUID
):
    run = await runs.create_run(user_id, "chat-1", "agent", None)
    for seq in (1, 2, 3):
        await runs.create_event(run.id, {"n": seq})
    await runs.update_status(run.id, AgentRunStatus.COMPLETED, None)

    replayable = await runs.get_replayable_run("chat-1")
    assert replayable is not None and replayable.id == run.id
    assert await runs.count_events(run.id) == 3
    assert await _read(runs, run.id, 2) == [{"n": 3}]
    assert await runs.get_replayable_run("chat-2") is None


async def test_a_run_given_up_on_names_its_task_and_start_until_the_next_run(
    runs: RunRepository, user_id: UUID
):
    failed = await runs.create_run(user_id, "chat-1", "agent", None)
    await runs.update_status(failed.id, AgentRunStatus.FAILED, "task-0")
    plain = await runs.get_abandoned_run("chat-1")
    before = utcnow()
    given_up = await runs.create_run(user_id, "chat-1", "agent", None)
    await runs.update_status(given_up.id, AgentRunStatus.ABANDONED, "task-1")
    named = await runs.get_abandoned_run("chat-1")
    unnamed = await runs.create_run(user_id, "chat-1", "agent", None)
    await runs.update_status(unnamed.id, AgentRunStatus.ABANDONED, None)
    nameless = await runs.get_abandoned_run("chat-1")
    await runs.create_run(user_id, "chat-1", "agent", None)

    assert plain is None
    assert named is not None and (named.id, named.task_id) == (given_up.id, "task-1")
    assert before <= as_utc(named.created_at) <= utcnow()
    assert nameless is not None and (nameless.id, nameless.task_id) == (
        unnamed.id,
        None,
    )
    assert await runs.get_abandoned_run("chat-1") is None


async def test_a_run_keeps_the_model_its_messages_ask_for(
    runs: RunRepository, user_id: UUID
):
    model = RunMetadata(model=ModelChoice(family="claude", model="claude-sonnet-5-5"))
    await runs.create_run(user_id, "chat-1", "agent", model)

    kept = await runs.get_replayable_run("chat-1")

    assert kept is not None and kept.run_metadata == model


async def test_a_dropped_listener_keeps_trying_until_postgres_takes_it_again(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
):
    repository = RunRepository(
        factory,
        EzcareerSettings(
            reconnect_initial_wait_seconds=0, reconnect_max_wait_seconds=0
        ),
    )
    attempts: list[int] = []

    async def listen() -> None:
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise ConnectionRefusedError("the database system is starting up")

    monkeypatch.setattr(repository, "listen", listen)
    repository._dropped(None)
    await repository._relistening

    assert len(attempts) == 3
