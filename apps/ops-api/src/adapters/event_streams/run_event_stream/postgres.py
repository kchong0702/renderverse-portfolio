import asyncio
from contextlib import suppress
from typing import Any

import asyncpg
from sqlalchemy import delete, func, insert, make_url, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, wait_exponential_jitter

from src.adapters.event_streams.run_event_stream.models import AgentEvent
from src.core.config import EzcareerSettings
from src.core.runners.enums import AgentRunStatus
from src.core.runners.models import AgentRun

_CHANNEL = "agent_runs"


class PostgresRunEventStream:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: EzcareerSettings,
        listen_url: str,
    ):
        """Keep run events in agent_events, deleted with their run, and wake readers in
        other processes with NOTIFY, listening on listen_url"""
        self._sessions = sessions
        """Sessions for reading and writing events"""

        self._listen_url = listen_url
        """Where the listening connection connects, keeping its session"""

        self._settings = settings
        """How long to wait before listening again"""

        self._listener: asyncpg.Connection | None = None
        """This process's one connection listening on the channel, once open"""

        self._listening: asyncio.Task[None] | None = None
        """Opening the listening connection, from the first waiting read or a drop"""

        self._readers: dict[str, set[asyncio.Event]] = {}
        """The event each waiting read in this process waits on, by run id"""

    def _wake(self, run_id: str) -> None:
        """Wake this process's readers of the run"""
        for woken in self._readers.get(run_id, ()):
            woken.set()

    def _notified(
        self, connection: asyncpg.Connection, pid: int, channel: str, run_id: str
    ) -> None:
        """Wake this process's readers of the run a notification names"""
        self._wake(run_id)

    async def _listen(self) -> None:
        """Open the connection listening for changed runs"""
        listener = await asyncpg.connect(
            make_url(self._listen_url)
            .set(drivername="postgresql")
            .render_as_string(hide_password=False)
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

    async def delete(self, run_id: str) -> None:
        """Delete the run's events, which deleting the run deletes too"""
        async with self._sessions() as session, session.begin():
            await session.execute(delete(AgentEvent).where(AgentEvent.run_id == run_id))

    async def _events(
        self, run_id: str, after: int
    ) -> list[tuple[int, dict[str, Any]]]:
        """The run's seq and event of each after seq `after`, in order"""
        async with self._sessions() as session:
            events = await session.scalars(
                select(AgentEvent)
                .where(AgentEvent.run_id == run_id, AgentEvent.seq > after)
                .order_by(AgentEvent.seq)
            )
            return [(event.seq, event.data) for event in events]

    async def read(
        self, run_id: str, after: int, wait: float
    ) -> list[tuple[int, dict[str, Any]]]:
        """The run's events after `after`, clamped to its last; when none and the run
        is running, wait up to `wait` seconds or until a NOTIFY or this process wakes"""
        if wait and self._listening is None:
            self._listening = asyncio.create_task(self._listen_again())
        woken = asyncio.Event()
        readers = self._readers.setdefault(run_id, set())
        readers.add(woken)
        try:
            async with self._sessions() as session:
                running = (
                    await session.scalar(
                        select(AgentRun.status).where(AgentRun.id == run_id)
                    )
                    == AgentRunStatus.RUNNING
                )
                after = min(
                    after,
                    await session.scalar(
                        select(func.coalesce(func.max(AgentEvent.seq), 0)).where(
                            AgentEvent.run_id == run_id
                        )
                    ),
                )
            if (events := await self._events(run_id, after)) or not running or not wait:
                return events
            with suppress(TimeoutError):
                await asyncio.wait_for(woken.wait(), timeout=wait)
            return await self._events(run_id, after)
        finally:
            readers.discard(woken)
            if not readers:
                del self._readers[run_id]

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


__all__ = ["PostgresRunEventStream"]
