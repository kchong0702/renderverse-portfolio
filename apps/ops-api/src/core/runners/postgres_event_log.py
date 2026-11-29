import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

import asyncpg
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, wait_exponential_jitter

from src.core.config import EzcareerSettings
from src.core.runners.enums import AgentRunStatus
from src.core.runners.models import AgentEvent, AgentRun

_CHANNEL = "agent_runs"


class PostgresRunEventLog:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: EzcareerSettings,
    ):
        """Keep run events in agent_events, deleted with their run, and wake readers in
        other processes with NOTIFY"""
        self._sessions = sessions
        """Sessions for reading and writing events"""

        self._settings = settings
        """How often readers poll and how long to wait before listening again"""

        self._listener: asyncpg.Connection | None = None
        """This process's one connection listening on the channel, once open"""

        self._listening: asyncio.Task[None] | None = None
        """Opening the listening connection, started by the first read or a drop"""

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

    async def _listen(self) -> None:
        """Open the connection listening for changed runs"""
        async with self._sessions() as session:
            url = session.get_bind().url
        listener = await asyncpg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False)
        )
        await listener.add_listener(_CHANNEL, self._notified)
        listener.add_termination_listener(self._dropped)
        self._listener = listener

    async def _listen_again(self) -> None:
        """Listen, retrying with backoff until it connects, as Postgres may still be
        starting"""
        async for attempt in AsyncRetrying(
            wait=wait_exponential_jitter(
                initial=self._settings.reconnect_initial_wait_seconds,
                max=self._settings.reconnect_max_wait_seconds,
            )
        ):
            with attempt:
                await self._listen()

    def _dropped(self, connection: asyncpg.Connection) -> None:
        """Listen again once the listening connection drops"""
        self._listener = None
        self._listening = asyncio.create_task(self._listen_again())

    async def append(self, run_id: str, data: dict[str, Any]) -> None:
        """Keep the run's next event and wake every process reading it, dropping it once
        the run is no longer running"""
        async with self._sessions() as session, session.begin():
            run = (
                await session.execute(
                    select(AgentRun.user_id, AgentRun.status)
                    .where(AgentRun.id == run_id)
                    .with_for_update()
                )
            ).first()
            if run is None or run.status != AgentRunStatus.RUNNING:
                return
            seq = await session.scalar(
                select(func.coalesce(func.max(AgentEvent.seq), 0) + 1).where(
                    AgentEvent.run_id == run_id
                )
            )
            await session.execute(
                insert(AgentEvent).values(
                    user_id=run.user_id, run_id=run_id, seq=seq, data=data
                )
            )
            await session.execute(select(func.pg_notify(_CHANNEL, run_id)))
        self._wake(run_id)

    async def end(self, run_id: str) -> None:
        """Wake every process reading the run, which then finds it ended"""
        async with self._sessions() as session, session.begin():
            await session.execute(select(func.pg_notify(_CHANNEL, run_id)))
        self._wake(run_id)

    async def read(
        self, run_id: str, after: int
    ) -> AsyncIterator[tuple[int, dict[str, Any]]]:
        """The run's events after `after`, clamped to its last, then each new one
        until its agent_runs row ends"""
        if self._listening is None:
            self._listening = asyncio.create_task(self._listen_again())
        async with self._sessions() as session:
            sent = min(
                after,
                await session.scalar(
                    select(func.coalesce(func.max(AgentEvent.seq), 0)).where(
                        AgentEvent.run_id == run_id
                    )
                ),
            )
        while True:
            changed = self._changed.setdefault(run_id, asyncio.Event())
            async with self._sessions() as session:
                status = await session.scalar(
                    select(AgentRun.status).where(AgentRun.id == run_id)
                )
                events = (
                    await session.scalars(
                        select(AgentEvent)
                        .where(AgentEvent.run_id == run_id, AgentEvent.seq > sent)
                        .order_by(AgentEvent.seq)
                    )
                ).all()
            for event in events:
                sent = event.seq
                yield event.seq, event.data
            if status != AgentRunStatus.RUNNING:
                self._changed.pop(run_id, None)
                return
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    changed.wait(), timeout=self._settings.run_poll_seconds
                )

    async def get_last(
        self, run_id: str, status: str | None = None
    ) -> dict[str, Any] | None:
        """The run's last event, or its last with that status; None when there is none"""
        query = select(AgentEvent.data).where(AgentEvent.run_id == run_id)
        if status is not None:
            query = query.where(AgentEvent.data["status"].as_string() == status)
        async with self._sessions() as session:
            return await session.scalar(query.order_by(AgentEvent.seq.desc()).limit(1))

    async def aclose(self) -> None:
        """Close this process's listening connection without listening again"""
        if self._listening is not None:
            self._listening.cancel()
        if self._listener is not None:
            self._listener.remove_termination_listener(self._dropped)
            await self._listener.close()


__all__ = ["PostgresRunEventLog"]
