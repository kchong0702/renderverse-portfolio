import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.actor import set_actor, user_actor
from src.clients.ezcareer import (
    Completed,
    EzcareerClient,
    MessageMetadata,
    RunEvent,
    TaskStatus,
    new_message,
)
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict
from src.core.runners import (
    AgentEvent,
    AgentRun,
    AgentRunCoordinator,
    AgentRunner,
    AgentRunStatus,
    RunLost,
    RunRepository,
    ToolExecutor,
)
from src.db.base import utcnow
from src.db.session import create_session_factory
from tests.core.conftest import needs_postgres, postgres_runs

SENT = MessageMetadata(created_at=utcnow(), timezone="UTC")

pytestmark = needs_postgres


class _Input(BaseModel):
    pass


async def _collect[T](events: AsyncIterator[T]) -> list[T]:
    return [data async for data in events]


def _runner(harness: object, engine: AsyncEngine, runs: RunRepository, settings):
    """A runner on the harness, its runs and its own coordinator"""
    return AgentRunner(
        cast(EzcareerClient, harness),
        ToolExecutor([], create_session_factory(engine)),
        runs,
        AgentRunCoordinator(runs, settings),
        settings,
    )


async def _start_turn(runner: AgentRunner, user_id: UUID) -> AsyncIterator[str]:
    """Start a career-director turn on chat-1 saying Hi"""
    run, _ = await runner.start_run(user_id, "chat-1", "career-director", None)
    return runner.stream(
        run,
        runner.start_turn(run, new_message("chat-1", "m-1", "Hi", _Input(), SENT)),
    )


async def test_another_process_follows_a_run_live(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    async with (
        aclosing(postgres_runs(engine, settings)) as writer,
        aclosing(postgres_runs(engine, settings)) as reader,
    ):
        await reader.listen()
        run = await writer.create_run(postgres_user, "chat-1", "agent", None)
        reading = asyncio.create_task(
            asyncio.wait_for(_collect(reader.list_events(run.id, 0)), timeout=2)
        )
        await asyncio.sleep(0.3)

        await writer.create_event(run.id, {"n": 1})
        await asyncio.sleep(0.3)
        await writer.create_event(run.id, {"n": 2})
        await writer.update_status(run.id, AgentRunStatus.COMPLETED, None)

        assert await reading == [{"n": 1}, {"n": 2}]
        assert await reader.count_events(run.id) == 2


async def test_a_reader_listens_again_after_its_connection_drops(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    async with (
        aclosing(postgres_runs(engine, settings)) as writer,
        aclosing(postgres_runs(engine, settings)) as reader,
    ):
        await reader.listen()
        first = await writer.create_run(postgres_user, "chat-1", "agent", None)
        await writer.update_status(first.id, AgentRunStatus.COMPLETED, None)
        await _collect(reader.list_events(first.id, 0))
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND query LIKE 'LISTEN%'"
                )
            )
        await asyncio.sleep(0.3)

        run = await writer.create_run(postgres_user, "chat-1", "agent", None)
        reading = asyncio.create_task(
            asyncio.wait_for(_collect(reader.list_events(run.id, 0)), timeout=2)
        )
        await asyncio.sleep(0.3)
        await writer.create_event(run.id, {"n": 1})
        await writer.update_status(run.id, AgentRunStatus.COMPLETED, None)

        assert await reading == [{"n": 1}]


async def test_a_run_whose_owner_went_quiet_stays_the_threads_current_run(
    engine: AsyncEngine, postgres_user: UUID
):
    async with aclosing(
        postgres_runs(
            engine, EzcareerSettings(heartbeat_seconds=0.1, dead_after_seconds=0.5)
        )
    ) as runs:
        run = await runs.create_run(postgres_user, "chat-1", "agent", None)
        await runs.create_event(run.id, {"n": 1})
        await asyncio.sleep(0.7)

        assert await runs.sweep() == []
        with pytest.raises(Conflict):
            await runs.create_run(postgres_user, "chat-1", "agent", None)
        replayable = await runs.get_replayable_run("chat-1")
        assert replayable is not None and replayable.id == run.id
        reading = asyncio.create_task(_collect(runs.list_events(run.id, 0)))
        await asyncio.sleep(0.3)
        assert not reading.done()

        await runs.update_status(run.id, AgentRunStatus.COMPLETED, None)
        assert await asyncio.wait_for(reading, timeout=2) == [{"n": 1}]


async def test_two_processes_starting_the_same_chat_at_once_run_one_turn(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    async with (
        aclosing(postgres_runs(engine, settings)) as first,
        aclosing(postgres_runs(engine, settings)) as second,
    ):
        results = await asyncio.gather(
            first.create_run(postgres_user, "chat-1", "agent", None),
            second.create_run(postgres_user, "chat-1", "agent", None),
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
    settings = EzcareerSettings()
    async with aclosing(postgres_runs(engine, settings)) as runs:
        runner = _runner(_Harness(), engine, runs, settings)
        await _collect(await _start_turn(runner, postgres_user))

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
    settings = EzcareerSettings(
        heartbeat_seconds=0.1,
        dead_after_seconds=0.5,
        sweep_seconds=0.1,
        reconnect_initial_wait_seconds=0.01,
        reconnect_max_wait_seconds=0.02,
    )
    quiet, done = _Quiet(), _Done()
    async with (
        aclosing(postgres_runs(engine, settings)) as first_runs,
        aclosing(postgres_runs(engine, settings)) as second_runs,
    ):
        first_coordinator = AgentRunCoordinator(first_runs, settings)
        second_coordinator = AgentRunCoordinator(second_runs, settings)
        first = AgentRunner(
            cast(EzcareerClient, quiet),
            ToolExecutor([], factory),
            first_runs,
            first_coordinator,
            settings,
        )
        second = AgentRunner(
            cast(EzcareerClient, done),
            ToolExecutor([], factory),
            second_runs,
            second_coordinator,
            settings,
        )

        def take_over_turn(run: AgentRun) -> None:
            second.stream(run, second.reconnect_turn(run))

        await _start_turn(first, postgres_user)
        await asyncio.sleep(0.7)

        second_coordinating = asyncio.create_task(
            second_coordinator.run(take_over_turn)
        )
        await asyncio.sleep(0.3)
        statuses = [
            e.split('"status":"')[1].split('"')[0]
            async for e in await second.reconnect_stream("chat-1", None)
        ]
        first_coordinating = asyncio.create_task(first_coordinator.run(take_over_turn))
        await asyncio.sleep(0.3)
        stopped = quiet.stopped
        first_coordinating.cancel()
        second_coordinating.cancel()
        await first_coordinator.aclose()
        await second_coordinator.aclose()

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
    settings = EzcareerSettings(heartbeat_seconds=0.1, dead_after_seconds=0.5)
    async with (
        aclosing(postgres_runs(engine, settings)) as first,
        aclosing(postgres_runs(engine, settings)) as second,
    ):
        run = await first.create_run(postgres_user, "chat-1", "agent", None)
        for _ in range(4):
            await asyncio.sleep(0.2)
            assert run.id in await first.heartbeat()
            assert await second.sweep() == []
            assert await first.sweep() == []

        await first.create_event(run.id, {"n": 1})


async def test_another_process_takes_over_a_quiet_run_and_its_owner_loses_it(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings(heartbeat_seconds=0.1, dead_after_seconds=0.5)
    async with (
        aclosing(postgres_runs(engine, settings)) as first,
        aclosing(postgres_runs(engine, settings)) as second,
    ):
        run = await first.create_run(postgres_user, "chat-1", "agent", None)
        await first.update_task(run.id, "task-1")
        await first.create_event(run.id, {"n": 1})
        done = await first.create_run(postgres_user, "chat-2", "agent", None)
        await first.update_status(done.id, AgentRunStatus.COMPLETED, None)
        await asyncio.sleep(0.7)

        [taken] = await second.sweep()

        assert (taken.id, taken.thread_id, taken.task_id) == (
            run.id,
            "chat-1",
            "task-1",
        )
        assert run.id not in await first.heartbeat()
        assert run.id in await second.heartbeat()
        with pytest.raises(RunLost):
            await first.create_event(run.id, {"n": "stale"})
        with pytest.raises(RunLost):
            await first.update_task(run.id, "task-2")
        with pytest.raises(RunLost):
            await first.update_status(run.id, AgentRunStatus.FAILED, None)
        await second.create_event(run.id, {"n": 2})
        await second.update_status(run.id, AgentRunStatus.COMPLETED, "task-1")

        assert await _collect(second.list_events(run.id, 0)) == [{"n": 1}, {"n": 2}]
        assert await second.get_paused_task("chat-1") is None
        assert (await first.create_run(postgres_user, "chat-1", "agent", None)).id != (
            run.id
        )


async def test_two_processes_sweeping_at_once_take_a_quiet_run_over_once(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings(heartbeat_seconds=0.1, dead_after_seconds=0.5)
    async with (
        aclosing(postgres_runs(engine, settings)) as first,
        aclosing(postgres_runs(engine, settings)) as second,
        aclosing(postgres_runs(engine, settings)) as third,
    ):
        run = await first.create_run(postgres_user, "chat-1", "agent", None)
        await asyncio.sleep(0.7)

        swept = await asyncio.gather(second.sweep(), third.sweep())

    assert sorted([taken.id for taken in runs] for runs in swept) == [[], [run.id]]


async def test_runs_unclaimed_on_shutdown_are_taken_over_at_once(
    engine: AsyncEngine, postgres_user: UUID
):
    settings = EzcareerSettings()
    async with (
        aclosing(postgres_runs(engine, settings)) as first,
        aclosing(postgres_runs(engine, settings)) as second,
    ):
        run = await first.create_run(postgres_user, "chat-1", "agent", None)
        assert await second.sweep() == []

        await first.unclaim_all()

        assert [taken.id for taken in await second.sweep()] == [run.id]
