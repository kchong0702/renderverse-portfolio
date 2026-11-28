import asyncio
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, wait_exponential_jitter

from src.clients.ezcareer import RunMetadata
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict
from src.core.runners.enums import AgentRunStatus
from src.core.runners.errors import RunLost
from src.core.runners.models import AgentEvent, AgentRun
from src.db.base import as_utc, utcnow

_CHANNEL = "agent_runs"


class RunRepository:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: EzcareerSettings,
    ):
        """Keep agent runs in Postgres so every ops-api process can replay and follow
        them; it opens sessions of its own, since a run outlives its request"""
        self._factory = session_factory
        """Sessions for reading and writing runs"""

        self._settings = settings
        """The replay window, when a run's owner counts as dead and how often to poll"""

        self._owner = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's owner id, new on each start so a restart never looks alive"""

        self._listener: asyncpg.Connection | None = None
        """This process's one connection listening on the channel, once listen opened
        it"""

        self._relistening: asyncio.Task[None] | None = None
        """Opening the listening connection again after it dropped"""

        self._changed: dict[str, asyncio.Event] = {}
        """The event each run's readers in this process wait on, by run id"""

    def _wake(self, run_id: str) -> None:
        """Wake this process's readers of the run"""
        if changed := self._changed.pop(run_id, None):
            changed.set()

    def _notified(
        self, connection: asyncpg.Connection, pid: int, channel: str, run_id: str
    ) -> None:
        """Wake this process's readers of the run a notification names"""
        self._wake(run_id)

    async def listen(self) -> None:
        """Open this process's connection listening for changed runs, so a reader in
        it wakes when another process writes"""
        async with self._factory() as session:
            url = session.get_bind().url
        listener = await asyncpg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False)
        )
        await listener.add_listener(_CHANNEL, self._notified)
        listener.add_termination_listener(self._dropped)
        self._listener = listener

    async def _listen_again(self) -> None:
        """Open the listening connection again, retrying with backoff until it
        connects, as Postgres may still be restarting"""
        async for attempt in AsyncRetrying(
            wait=wait_exponential_jitter(
                initial=self._settings.reconnect_initial_wait_seconds,
                max=self._settings.reconnect_max_wait_seconds,
            )
        ):
            with attempt:
                await self.listen()

    def _dropped(self, connection: asyncpg.Connection) -> None:
        """Listen again once the listening connection drops"""
        self._listener = None
        self._relistening = asyncio.create_task(self._listen_again())

    async def create_run(
        self,
        user_id: UUID,
        thread_id: str,
        agent: str,
        run_metadata: RunMetadata | None,
        task_id: str | None = None,
    ) -> AgentRun:
        """Open a running run of the user's agent on thread_id, following task_id if
        given, in place of the thread's last run; Conflict while that one is running"""
        async with self._factory() as session, session.begin():
            await session.execute(
                select(func.pg_advisory_xact_lock(func.hashtext(thread_id)))
            )
            running = await session.scalar(
                select(AgentRun.id).where(
                    AgentRun.thread_id == thread_id,
                    AgentRun.status == AgentRunStatus.RUNNING,
                )
            )
            if running:
                raise Conflict("Wait for the current reply to finish")
            await session.execute(
                delete(AgentRun).where(AgentRun.thread_id == thread_id)
            )
            run = AgentRun(
                id=secrets.token_hex(8),
                user_id=user_id,
                thread_id=thread_id,
                agent=agent,
                run_metadata=run_metadata,
                task_id=task_id,
                status=AgentRunStatus.RUNNING,
                owner=self._owner,
                heartbeat_at=func.now(),
            )
            session.add(run)
        return run

    async def create_event(self, run_id: str, data: dict[str, Any]) -> None:
        """Keep the run's next event and wake every process reading it; RunLost once
        another process took the run over"""
        async with self._factory() as session, session.begin():
            user_id = await session.scalar(
                select(AgentRun.user_id)
                .where(AgentRun.id == run_id, AgentRun.owner == self._owner)
                .with_for_update()
            )
            if user_id is None:
                raise RunLost(run_id)
            seq = await session.scalar(
                select(func.coalesce(func.max(AgentEvent.seq), 0) + 1).where(
                    AgentEvent.run_id == run_id
                )
            )
            await session.execute(
                insert(AgentEvent).values(
                    user_id=user_id, run_id=run_id, seq=seq, data=data
                )
            )
            await session.execute(select(func.pg_notify(_CHANNEL, run_id)))
        self._wake(run_id)

    async def update_task(self, run_id: str, task_id: str) -> None:
        """Keep the A2A task the run follows; RunLost once another process took the
        run over"""
        async with self._factory() as session, session.begin():
            if (
                await session.scalar(
                    update(AgentRun)
                    .where(AgentRun.id == run_id, AgentRun.owner == self._owner)
                    .values(task_id=task_id)
                    .returning(AgentRun.id)
                )
                is None
            ):
                raise RunLost(run_id)

    async def update_status(
        self, run_id: str, status: AgentRunStatus, task_id: str | None
    ) -> None:
        """Mark the run ended with status and the A2A task it ran, and wake every
        process reading it; RunLost once another process took the run over"""
        async with self._factory() as session, session.begin():
            if (
                await session.scalar(
                    update(AgentRun)
                    .where(AgentRun.id == run_id, AgentRun.owner == self._owner)
                    .values(status=status, task_id=task_id, finished_at=utcnow())
                    .returning(AgentRun.id)
                )
                is None
            ):
                raise RunLost(run_id)
            await session.execute(select(func.pg_notify(_CHANNEL, run_id)))
        self._wake(run_id)

    async def get_replayable_run(self, thread_id: str) -> AgentRun | None:
        """thread_id's run a client may still read; None once it ended over
        replay_ttl_seconds ago"""
        replay_after = utcnow() - timedelta(seconds=self._settings.replay_ttl_seconds)
        async with self._factory() as session:
            run = await session.scalar(
                select(AgentRun).where(AgentRun.thread_id == thread_id)
            )
        if run is None or (
            run.finished_at is not None and as_utc(run.finished_at) < replay_after
        ):
            return None
        return run

    async def count_events(self, run_id: str) -> int:
        """How many events the run kept so far"""
        async with self._factory() as session:
            return (
                await session.execute(
                    select(func.count()).where(AgentEvent.run_id == run_id)
                )
            ).scalar_one()

    async def get_paused_task(self, thread_id: str) -> tuple[str, str] | None:
        """The task thread_id's last run paused on and the status of its last event;
        None unless that run ended asking the user"""
        async with self._factory() as session:
            run = await session.scalar(
                select(AgentRun).where(AgentRun.thread_id == thread_id)
            )
            if (
                run is None
                or run.status != AgentRunStatus.INPUT_REQUIRED
                or run.task_id is None
            ):
                return None
            last = await session.scalar(
                select(AgentEvent.data)
                .where(AgentEvent.run_id == run.id)
                .order_by(AgentEvent.seq.desc())
                .limit(1)
            )
        return run.task_id, last["status"] if last else ""

    async def get_abandoned_run(self, thread_id: str) -> AgentRun | None:
        """thread_id's last run when ops-api gave up following it; None otherwise"""
        async with self._factory() as session:
            return await session.scalar(
                select(AgentRun).where(
                    AgentRun.thread_id == thread_id,
                    AgentRun.status == AgentRunStatus.ABANDONED,
                )
            )

    async def list_events(
        self, run_id: str, after: int
    ) -> AsyncIterator[dict[str, Any]]:
        """The run's events after the first `after`, then each new one until it ends"""
        sent = after
        while True:
            changed = self._changed.setdefault(run_id, asyncio.Event())
            async with self._factory() as session:
                run = await session.get(AgentRun, run_id)
                events = (
                    await session.scalars(
                        select(AgentEvent)
                        .where(AgentEvent.run_id == run_id, AgentEvent.seq > sent)
                        .order_by(AgentEvent.seq)
                    )
                ).all()
            for event in events:
                sent = event.seq
                yield event.data
            if run is None or run.status != AgentRunStatus.RUNNING:
                self._changed.pop(run_id, None)
                return
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    changed.wait(), timeout=self._settings.run_poll_seconds
                )

    async def heartbeat(self) -> set[str]:
        """Mark this process alive on every running run it owns and return their ids"""
        async with self._factory() as session, session.begin():
            return set(
                (
                    await session.scalars(
                        update(AgentRun)
                        .where(
                            AgentRun.owner == self._owner,
                            AgentRun.status == AgentRunStatus.RUNNING,
                        )
                        .values(heartbeat_at=func.now())
                        .returning(AgentRun.id)
                    )
                ).all()
            )

    async def sweep(self) -> list[AgentRun]:
        """Take over every running run whose owner missed its heartbeats past
        dead_after_seconds"""
        async with self._factory() as session, session.begin():
            return list(
                (
                    await session.scalars(
                        update(AgentRun)
                        .where(
                            AgentRun.status == AgentRunStatus.RUNNING,
                            AgentRun.owner.is_distinct_from(self._owner),
                            AgentRun.heartbeat_at
                            < func.now()
                            - timedelta(seconds=self._settings.dead_after_seconds),
                        )
                        .values(owner=self._owner, heartbeat_at=func.now())
                        .returning(AgentRun)
                    )
                ).all()
            )

    async def unclaim_all(self) -> None:
        """Date back the heartbeat of this process's running runs, so the next sweep
        anywhere takes them over"""
        async with self._factory() as session, session.begin():
            await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.owner == self._owner,
                    AgentRun.status == AgentRunStatus.RUNNING,
                )
                .values(heartbeat_at=func.now() - timedelta(hours=1))
            )

    async def aclose(self) -> None:
        """Close this process's listening connection without listening again"""
        if self._relistening is not None:
            self._relistening.cancel()
        if self._listener is not None:
            self._listener.remove_termination_listener(self._dropped)
            await self._listener.close()


__all__ = ["RunRepository"]
