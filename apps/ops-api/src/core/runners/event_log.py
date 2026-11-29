from collections.abc import AsyncIterator
from typing import Any, Protocol


class RunEventLog(Protocol):
    async def append(self, run_id: str, data: dict[str, Any]) -> None:
        """Add the run's next event at seq last+1 and wake its readers in every process;
        drop it once the run has ended"""

    async def end(self, run_id: str) -> None:
        """Stop the run's readers; keep its events replay_ttl_seconds after this"""

    def read(
        self, run_id: str, after: int
    ) -> AsyncIterator[tuple[int, dict[str, Any]]]:
        """Seq and event after seq `after`, clamped to the last, then new ones until end,
        or until the run is no longer running when end never came"""

    async def get_last(
        self, run_id: str, status: str | None = None
    ) -> dict[str, Any] | None:
        """The run's last event, or its last with that status; None when there is none"""

    async def aclose(self) -> None:
        """Release what this process's log holds open"""


__all__ = ["RunEventLog"]
