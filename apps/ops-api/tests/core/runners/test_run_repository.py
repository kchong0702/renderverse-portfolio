from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.ezcareer import ModelChoice, RunMetadata
from src.core.runners import AgentRun, AgentRunStatus, RunRepository
from src.db.session import create_session_factory
from tests.core.conftest import needs_postgres


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def backend(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def user_id(request: pytest.FixtureRequest, backend: str) -> UUID:
    return uuid4() if backend == "sqlite" else request.getfixturevalue("postgres_user")


@pytest.fixture
def sessions(
    request: pytest.FixtureRequest,
    backend: str,
    factory: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    if backend == "sqlite":
        return factory
    return create_session_factory(request.getfixturevalue("engine"))


async def _create(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    thread_id: str = "chat-1",
    owner: str = "first",
    run_metadata: RunMetadata | None = None,
) -> AgentRun:
    """A running run of owner's on the thread, beating now"""
    async with sessions() as session, session.begin():
        repository = RunRepository(session)
        await repository.lock_thread(thread_id)
        await repository.delete_thread_runs(thread_id)
        return await repository.create(
            AgentRun(
                id=uuid4().hex[:16],
                user_id=user_id,
                thread_id=thread_id,
                agent="agent",
                run_metadata=run_metadata,
                status=AgentRunStatus.RUNNING,
                owner=owner,
                heartbeat_at=func.now(),
            )
        )


async def test_a_thread_keeps_only_its_latest_run(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
):
    await _create(sessions, user_id)
    model = RunMetadata(model=ModelChoice(family="claude", model="claude-sonnet-5-5"))
    latest = await _create(sessions, user_id, run_metadata=model)

    async with sessions() as session:
        repository = RunRepository(session)
        kept = await repository.get_thread_run("chat-1")
        other = await repository.get_thread_run("chat-2")

    assert kept is not None and (kept.id, kept.run_metadata) == (latest.id, model)
    assert other is None


async def test_only_a_runs_owner_saves_its_task_and_end(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
):
    run = await _create(sessions, user_id)

    async with sessions() as session, session.begin():
        repository = RunRepository(session)
        saved = [
            await repository.update_task(run.id, "second", "task-2"),
            await repository.update_task(run.id, "first", "task-1"),
            await repository.update_status(
                run.id, "second", AgentRunStatus.FAILED, None
            ),
            await repository.update_status(
                run.id, "first", AgentRunStatus.COMPLETED, "task-1"
            ),
        ]
    async with sessions() as session:
        ended = await RunRepository(session).get_thread_run("chat-1")

    assert saved == [False, True, False, True]
    assert ended is not None
    assert (ended.status, ended.task_id) == (AgentRunStatus.COMPLETED, "task-1")
    assert ended.finished_at is not None


async def test_heartbeats_touch_only_the_owners_running_runs(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
):
    running = await _create(sessions, user_id, "chat-1")
    ended = await _create(sessions, user_id, "chat-2")
    await _create(sessions, user_id, "chat-3", owner="second")
    async with sessions() as session, session.begin():
        await RunRepository(session).update_status(
            ended.id, "first", AgentRunStatus.COMPLETED, None
        )

    async with sessions() as session, session.begin():
        beating = await RunRepository(session).update_heartbeats("first")

    assert beating == {running.id}


@pytest.mark.parametrize("backend", [pytest.param("postgres", marks=needs_postgres)])
async def test_a_run_is_claimed_once_its_heartbeat_is_older_than_dead_after(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
):
    run = await _create(sessions, user_id)

    async with sessions() as session, session.begin():
        repository = RunRepository(session)
        alive = await repository.claim_dead_runs("second", timedelta(seconds=30))
        await repository.update_heartbeats("first", behind=timedelta(hours=1))
        own = await repository.claim_dead_runs("first", timedelta(seconds=30))
        [claimed] = await repository.claim_dead_runs("second", timedelta(seconds=30))
        again = await repository.claim_dead_runs("third", timedelta(seconds=30))

    assert (alive, own, again) == ([], [], [])
    assert (claimed.id, claimed.owner) == (run.id, "second")
