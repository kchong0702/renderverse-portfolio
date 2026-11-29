import asyncio
import secrets
import socket
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.adapters.event_streams.run_event_stream.protocol import RunEventStream
from src.clients.ezcareer import RunMetadata
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict
from src.core.logging import get_logger
from src.core.runners.agent_runner import AgentRunner
from src.core.runners.enums import AgentRunStatus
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
        event_stream: RunEventStream,
        runner: AgentRunner,
        settings: EzcareerSettings,
    ):
        """Supervise the runs this process owns and take over those of dead processes,
        on sessions of its own since a run outlives its request"""
        self.owner = f"{socket.gethostname()}:{uuid4().hex}"
        """This process's owner id, new on each start so a restart never looks alive"""

        self._sessions = sessions
        """Sessions for saving which process owns each run and how it ended"""

        self._event_stream = event_stream
        """Where each run's events are kept"""

        self._runner = runner
        """What carries on the runs taken over from dead processes"""

        self._settings = settings
        """How often to heartbeat and sweep, and when an owner counts as dead"""

        self._tasks: dict[str, asyncio.Task[tuple[AgentRunStatus, str | None]]] = {}
        """The task of each run this process owns, until it ends"""

        self._supervise_tasks: set[asyncio.Task[None]] = set()
        """The tasks waiting for each run's task to save its end, which shutdown
        waits for"""

        self._looping: asyncio.Future[list[None]] | None = None
        """The heartbeat and sweep loops, once started"""

    async def register_run(
        self,
        user_id: UUID,
        thread_id: str,
        agent: str,
        run_metadata: RunMetadata | None,
        task_id: str | None = None,
    ) -> AgentRun:
        """A new run of the user's agent on the thread owned here, following task_id
        if given and replacing its last run and events; Conflict while that runs"""
        async with self._sessions() as session, session.begin():
            repository = RunRepository(session)
            await repository.lock_thread(thread_id)
            current = await repository.get_thread_run(thread_id)
            if current is not None and current.status == AgentRunStatus.RUNNING:
                raise Conflict("Wait for the current reply to finish")
            await repository.delete_thread_runs(thread_id)
            agent_run = await repository.create(
                AgentRun(
                    id=secrets.token_hex(8),
                    user_id=user_id,
                    thread_id=thread_id,
                    agent=agent,
                    run_metadata=run_metadata,
                    task_id=task_id,
                    status=AgentRunStatus.RUNNING,
                    owner=self.owner,
                    heartbeat_at=func.now(),
                )
            )
        if current is not None:
            await self._event_stream.delete(current.id)
        return agent_run

    async def _supervise_run(
        self,
        agent_run: AgentRun,
        task: asyncio.Task[tuple[AgentRunStatus, str | None]],
    ) -> None:
        """Once the run's task ends, save how and stop its readers, then drop its
        task's tool results; a cancelled task leaves the run running"""
        await asyncio.wait([task])
        if self._tasks.get(agent_run.id) is not task:
            return
        del self._tasks[agent_run.id]
        if task.cancelled():
            return
        status, task_id = task.result()
        async with self._sessions() as session, session.begin():
            saved = await RunRepository(session).update_status(
                agent_run.id, self.owner, status, task_id
            )
        if not saved:
            logger.warning("run_lost", run_id=agent_run.id)
            return
        await self._event_stream.end(agent_run.id)
        if task_id:
            async with self._sessions() as session, session.begin():
                await RunRepository(session).delete_tool_results(task_id)

    def supervise(
        self,
        agent_run: AgentRun,
        task: asyncio.Task[tuple[AgentRunStatus, str | None]],
    ) -> None:
        """Keep the run's task until it ends and save its end, cancelling a stale
        task of the run"""
        if stale := self._tasks.get(agent_run.id):
            stale.cancel()
        self._tasks[agent_run.id] = task
        supervise_task = asyncio.create_task(self._supervise_run(agent_run, task))
        self._supervise_tasks.add(supervise_task)
        supervise_task.add_done_callback(self._supervise_tasks.discard)

    async def fail_run(self, agent_run: AgentRun) -> None:
        """End a run whose turn never started as failed and stop its readers"""
        async with self._sessions() as session, session.begin():
            saved = await RunRepository(session).update_status(
                agent_run.id, self.owner, AgentRunStatus.FAILED, None
            )
        if saved:
            await self._event_stream.end(agent_run.id)

    async def heartbeat(self) -> None:
        """Mark this process's runs alive and cancel the task of each run another
        process took over"""
        tasks = dict(self._tasks)
        async with self._sessions() as session, session.begin():
            owned = await RunRepository(session).update_heartbeats(self.owner)
        for run_id, task in tasks.items():
            if run_id not in owned and self._tasks.get(run_id) is task:
                logger.warning("run_lost", run_id=run_id)
                del self._tasks[run_id]
                task.cancel()

    async def sweep(self) -> None:
        """Claim the runs of dead processes and carry each on here"""
        async with self._sessions() as session, session.begin():
            runs = await RunRepository(session).claim_dead_runs(
                self.owner, timedelta(seconds=self._settings.dead_after_seconds)
            )
        for run in runs:
            logger.info("run_taken_over", run_id=run.id)
            self.supervise(run, asyncio.create_task(self._runner.run(run, None)))

    def start(self) -> None:
        """Heartbeat and sweep at once and then on their intervals until aclose"""
        self._looping = asyncio.gather(
            _loop_step("heartbeat", self._settings.heartbeat_seconds, self.heartbeat),
            _loop_step("sweep", self._settings.sweep_seconds, self.sweep),
        )

    async def aclose(self) -> None:
        """Stop the loops and every run's task, wait for runs saving their end, and
        let the next process take the rest over at once"""
        if self._looping is not None:
            self._looping.cancel()
            with suppress(asyncio.CancelledError):
                await self._looping
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._supervise_tasks, return_exceptions=True)
        async with self._sessions() as session, session.begin():
            await RunRepository(session).update_heartbeats(
                self.owner, behind=timedelta(hours=1)
            )


__all__ = ["AgentRunCoordinator"]
