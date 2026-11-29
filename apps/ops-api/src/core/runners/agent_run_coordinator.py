import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from functools import partial
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.ezcareer import Cancelled, Completed, Failed, TaskStarted
from src.core.config import EzcareerSettings
from src.core.logging import get_logger
from src.core.runners.enums import AgentRunStatus
from src.core.runners.errors import HarnessGivenUp, RunLost
from src.core.runners.event_log import RunEventLog
from src.core.runners.models import AgentRun
from src.core.runners.repository import RunRepository

logger = get_logger(__name__)


async def _loop_step(
    name: str, seconds: float, step: Callable[[], Awaitable[None]]
) -> None:
    """Calls step now and every seconds after, logging a failed call as name_failed
    and carrying on"""
    while True:
        try:
            await step()
        except Exception:
            logger.exception(f"{name}_failed")
        await asyncio.sleep(seconds)


class AgentRunCoordinator:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        event_log: RunEventLog,
        settings: EzcareerSettings,
    ):
        """Write the runs this process owns and take over those of dead processes, on
        sessions of its own since a run outlives its request"""
        self.owner = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's owner id, new on each start so a restart never looks alive"""

        self._sessions = sessions
        """Sessions for saving which process owns each run and how it ended"""

        self._event_log = event_log
        """Where each run's events are kept"""

        self._settings = settings
        """How often to heartbeat and sweep, and when an owner counts as dead"""

        self._runs: dict[str, asyncio.Task[None]] = {}
        """The writing task of each run this process owns, until it saves the run's
        end"""

        self._writers: set[asyncio.Task[None]] = set()
        """Every writing task until it ends, which shutdown waits for"""

    async def _write(self, run: AgentRun, events: AsyncIterator[BaseModel]) -> None:
        """Keep the run's events and the task each TaskStarted names, then end the run
        as they ended and drop its task's tool results; a shutdown or takeover won't"""
        try:
            last = None
            async for event in events:
                if isinstance(event, TaskStarted):
                    run.task_id = event.task_id
                    async with self._sessions() as session, session.begin():
                        if not await RunRepository(session).update_task(
                            run.id, self.owner, event.task_id
                        ):
                            raise RunLost(run.id)
                await self._event_log.append(run.id, event.model_dump(mode="json"))
                last = event
            match last:
                case Completed():
                    status = AgentRunStatus.COMPLETED
                case Cancelled():
                    status = AgentRunStatus.CANCELLED
                case Failed() | None:
                    status = AgentRunStatus.FAILED
                case _:
                    status = AgentRunStatus.INPUT_REQUIRED
        except HarnessGivenUp:
            status = AgentRunStatus.ABANDONED
        except RunLost:
            logger.warning("run_lost", run_id=run.id)
            return
        except Exception:
            logger.exception("run_failed", run_id=run.id)
            status = AgentRunStatus.FAILED
        finally:
            if self._runs.get(run.id) is asyncio.current_task():
                del self._runs[run.id]
        async with self._sessions() as session, session.begin():
            saved = await RunRepository(session).update_status(
                run.id, self.owner, status, run.task_id
            )
        if not saved:
            logger.warning("run_lost", run_id=run.id)
            return
        await self._event_log.end(run.id)
        if run.task_id:
            async with self._sessions() as session, session.begin():
                await RunRepository(session).delete_tool_results(run.task_id)

    def start(self, run: AgentRun, events: AsyncIterator[BaseModel]) -> None:
        """Write the run's events in a task this process owns, cancelling a stale
        writer of the run"""
        if stale := self._runs.get(run.id):
            stale.cancel()
        writer = asyncio.create_task(self._write(run, events))
        self._runs[run.id] = writer
        self._writers.add(writer)
        writer.add_done_callback(self._writers.discard)

    async def heartbeat(self) -> None:
        """Mark this process's runs alive and cancel the writer of each run another
        process took over"""
        runs = dict(self._runs)
        async with self._sessions() as session, session.begin():
            owned = await RunRepository(session).update_heartbeats(self.owner)
        for run_id, writer in runs.items():
            if run_id not in owned and self._runs.get(run_id) is writer:
                logger.warning("run_lost", run_id=run_id)
                del self._runs[run_id]
                writer.cancel()

    async def sweep(self, take_over: Callable[[AgentRun], None]) -> None:
        """Claim the runs of dead processes and hand each to take_over"""
        async with self._sessions() as session, session.begin():
            runs = await RunRepository(session).claim_dead_runs(
                self.owner, timedelta(seconds=self._settings.dead_after_seconds)
            )
        for run in runs:
            logger.info("run_taken_over", run_id=run.id)
            take_over(run)

    async def run(self, take_over: Callable[[AgentRun], None]) -> None:
        """Heartbeat and sweep at once and then on their intervals until cancelled"""
        await asyncio.gather(
            _loop_step("heartbeat", self._settings.heartbeat_seconds, self.heartbeat),
            _loop_step(
                "sweep", self._settings.sweep_seconds, partial(self.sweep, take_over)
            ),
        )

    async def aclose(self) -> None:
        """Stop writing every run, wait for writers saving their run's end, and let
        the next process take the rest over at once"""
        for writer in self._runs.values():
            writer.cancel()
        await asyncio.gather(*self._writers, return_exceptions=True)
        async with self._sessions() as session, session.begin():
            await RunRepository(session).update_heartbeats(
                self.owner, behind=timedelta(hours=1)
            )


__all__ = ["AgentRunCoordinator"]
