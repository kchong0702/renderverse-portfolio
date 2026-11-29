from typing import Any, Protocol


class RunEventStream(Protocol):
    async def append(self, run_id: str, data: dict[str, Any]) -> None:
        """Add the run's next event, numbered 1, 2, 3… by the stream, and wake its
        readers in every process; drop it once the run has ended"""

    async def read(
        self, run_id: str, after: int, wait: float
    ) -> list[tuple[int, dict[str, Any]]]:
        """Seq and event of each after seq `after`, clamped to the last; when none and
        the run hasn't ended, wait up to `wait` seconds or until woken"""

    async def end(self, run_id: str) -> None:
        """Wake every reader of the run, whose end is saved, and drop its later
        appends; keep its events until delete"""

    async def delete(self, run_id: str) -> None:
        """Delete the run's events, once the run is replaced"""

    async def get_last(
        self, run_id: str, status: str | None = None
    ) -> dict[str, Any] | None:
        """The run's last event, or its last with that status; None when there is none"""

    async def aclose(self) -> None:
        """Release what this process's stream holds open"""


__all__ = ["RunEventStream"]
