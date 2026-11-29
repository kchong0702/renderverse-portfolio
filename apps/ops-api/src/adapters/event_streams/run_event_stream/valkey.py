import json
from typing import Any

from valkey.asyncio import Valkey

from src.core.config import EzcareerSettings


def _keys(run_id: str) -> list[str]:
    """The run's event stream, seq counter and ended flag, in one cluster slot"""
    return [
        f"run:{{{run_id}}}:events",
        f"run:{{{run_id}}}:seq",
        f"run:{{{run_id}}}:ended",
    ]


class ValkeyRunEventStream:
    def __init__(self, url: str, settings: EzcareerSettings):
        """Keep each run's events in a Valkey stream whose entry ids are their seqs,
        waking readers blocked on it, up to settings.run_poll_seconds, in every process"""
        self._client = Valkey.from_url(
            url, decode_responses=True, socket_timeout=settings.run_poll_seconds + 5
        )
        """The connections to Valkey"""

        self._append = self._client.register_script(
            """
            if redis.call('EXISTS', KEYS[3]) == 1 then
              return 0
            end
            local seq = redis.call('INCR', KEYS[2])
            redis.call('XADD', KEYS[1], seq .. '-0', 'data', ARGV[1])
            return seq
            """
        )
        """Adds the run's next event as {seq}-0 unless the run has ended"""

        self._end = self._client.register_script(
            """
            if redis.call('SET', KEYS[3], 1, 'NX') then
              redis.call('XADD', KEYS[1], (redis.call('GET', KEYS[2]) or '0') .. '-1', 'end', 1)
            end
            """
        )
        """Marks the run ended and adds a {seq}-1 entry that wakes its readers"""

    async def append(self, run_id: str, data: dict[str, Any]) -> None:
        """Add the run's next event as entry {seq}-0, which wakes readers blocked on it;
        drop it once the run has ended"""
        await self._append(keys=_keys(run_id), args=[json.dumps(data)])

    async def read(
        self, run_id: str, after: int, wait: float
    ) -> list[tuple[int, dict[str, Any]]]:
        """The run's events after `after`, clamped to its last; when none, block up to
        `wait` seconds for the next entry, skipping the one end adds"""
        events, seq, _ = _keys(run_id)
        after = min(after, int(await self._client.get(seq) or 0))
        found = await self._client.xread(
            {events: f"{after}-0"}, block=int(wait * 1000) or None
        )
        return [
            (int(entry_id.removesuffix("-0")), json.loads(fields["data"]))
            for _, entries in found
            for entry_id, fields in entries
            if "data" in fields
        ]

    async def end(self, run_id: str) -> None:
        """Mark the run ended and wake its readers with entry {seq}-1 after its last
        event"""
        await self._end(keys=_keys(run_id))

    async def delete(self, run_id: str) -> None:
        """Delete the run's keys"""
        await self._client.delete(*_keys(run_id))

    async def get_last(
        self, run_id: str, status: str | None = None
    ) -> dict[str, Any] | None:
        """The run's last event, or its last with that status; None when there is none"""
        newest = "+"
        while entries := await self._client.xrevrange(
            _keys(run_id)[0], newest, "-", count=100
        ):
            for data in (json.loads(f["data"]) for _, f in entries if "data" in f):
                if status is None or data.get("status") == status:
                    return data
            newest = f"({entries[-1][0]}"
        return None

    async def aclose(self) -> None:
        """Close this process's connections to Valkey"""
        await self._client.aclose()


__all__ = ["ValkeyRunEventStream"]
