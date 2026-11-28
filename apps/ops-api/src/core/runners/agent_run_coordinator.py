import asyncio
from collections.abc import Awaitable, Callable
from functools import partial

from src.core.config import EzcareerSettings
from src.core.logging import get_logger
from src.core.runners.models import AgentRun
from src.core.runners.repository import RunRepository

logger = get_logger(__name__)


async def _loop_step(
    name: str, seconds: float, step: Callable[[], Awaitable[None]]
) -> None:
    """Calls step every seconds, logging a failed call as name_failed and carrying on"""
    while True:
        await asyncio.sleep(seconds)
        try:
            await step()
        except Exception:
            logger.exception(f"{name}_failed")


class AgentRunCoordinator:
    def __init__(self, repository: RunRepository, settings: EzcareerSettings):
        """Owns the runs this process writes and takes over those of dead processes"""
        self._repository = repository
        """Which process owns each running run"""

        self._settings = settings
        """How often to heartbeat and sweep"""

        self._runs: dict[str, asyncio.Task[None]] = {}
        """The writing task of each run this process owns, until it saves the run's
        end"""

        self._writers: set[asyncio.Task[None]] = set()
        """Every writing task until it ends, which shutdown waits for"""

    def claim(self, run_id: str, writer: asyncio.Task[None]) -> None:
        """Keeps the run's writer to cancel when another process takes the run over,
        cancelling a stale writer of the run"""
        if stale := self._runs.get(run_id):
            stale.cancel()
        self._runs[run_id] = writer
        self._writers.add(writer)
        writer.add_done_callback(self._writers.discard)

    def unclaim(self, run_id: str) -> None:
        """Stops cancelling the run's writer, which then saves the run's end"""
        if self._runs.get(run_id) is asyncio.current_task():
            del self._runs[run_id]

    async def heartbeat(self) -> None:
        """Marks this process's runs alive and cancels the writer of each run another
        process took over"""
        runs = dict(self._runs)
        owned = await self._repository.heartbeat()
        for run_id, writer in runs.items():
            if run_id not in owned and self._runs.get(run_id) is writer:
                logger.warning("run_lost", run_id=run_id)
                del self._runs[run_id]
                writer.cancel()

    async def sweep(self, take_over_turn: Callable[[AgentRun], None]) -> None:
        """Takes over the runs of dead processes and hands each to take_over_turn"""
        for run in await self._repository.sweep():
            logger.info("run_taken_over", run_id=run.id)
            take_over_turn(run)

    async def run(self, take_over_turn: Callable[[AgentRun], None]) -> None:
        """Heartbeats and sweeps on their intervals until cancelled"""
        await asyncio.gather(
            _loop_step("heartbeat", self._settings.heartbeat_seconds, self.heartbeat),
            _loop_step(
                "sweep",
                self._settings.sweep_seconds,
                partial(self.sweep, take_over_turn),
            ),
        )

    async def aclose(self) -> None:
        """Stops writing every run, waits for writers saving their run's end, and lets
        the next process take the rest over at once"""
        for writer in self._runs.values():
            writer.cancel()
        await asyncio.gather(*self._writers, return_exceptions=True)
        await self._repository.unclaim_all()


__all__ = ["AgentRunCoordinator"]
