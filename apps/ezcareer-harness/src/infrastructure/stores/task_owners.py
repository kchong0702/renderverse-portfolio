import socket
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import override
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from src.infrastructure.stores.models import TaskOwner


class TaskOwners(ABC):
    def __init__(self) -> None:
        """Names this process start, so a restarted pod never passes for the old one"""
        self.owner_id = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's name in the owner column, its host and a random suffix"""

    @abstractmethod
    async def claim(self, task_id: str) -> None:
        """Makes this process the task's owner"""

    @abstractmethod
    async def unclaim(self, task_id: str) -> None:
        """Deletes the task's row while this process owns it"""

    @abstractmethod
    async def owns(self, task_id: str) -> bool:
        """Whether this process still owns the task"""

    @abstractmethod
    async def heartbeat(self) -> set[str]:
        """Refreshes the heartbeat of every task this process owns; returns their
        ids"""

    @abstractmethod
    async def take_over_dead(self, dead_after_seconds: float) -> list[str]:
        """Takes over each task whose other owner has not beaten for
        dead_after_seconds; returns their ids"""

    @abstractmethod
    async def take_over_unowned(self, task_id: str, dead_after_seconds: float) -> bool:
        """Owns the task unless a live owner holds it; whether it did"""

    @abstractmethod
    async def hand_over_all(self) -> None:
        """Marks this process's tasks dead so the next sweep elsewhere takes them"""


class PostgresTaskOwners(TaskOwners):
    def __init__(self, engine: AsyncEngine) -> None:
        """Task owners in the task_owners table, by the database's clock"""
        super().__init__()
        self.sessions = async_sessionmaker(engine)
        """Opens sessions on the harness's schema, which holds task_owners"""

    @override
    async def claim(self, task_id: str) -> None:
        """Upserts the task's row with this process as owner"""
        async with self.sessions.begin() as session:
            await session.execute(
                insert(TaskOwner)
                .values(task_id=task_id, owner=self.owner_id)
                .on_conflict_do_update(
                    index_elements=[TaskOwner.task_id],
                    set_={"owner": self.owner_id, "heartbeat_at": func.now()},
                )
            )

    @override
    async def unclaim(self, task_id: str) -> None:
        """Deletes the task's row where this process is the owner"""
        async with self.sessions.begin() as session:
            await session.execute(
                delete(TaskOwner).where(
                    TaskOwner.task_id == task_id,
                    TaskOwner.owner == self.owner_id,
                )
            )

    @override
    async def owns(self, task_id: str) -> bool:
        """Whether the task's row names this process"""
        async with self.sessions() as session:
            owner = await session.scalar(
                select(TaskOwner.owner).where(TaskOwner.task_id == task_id)
            )
            return owner == self.owner_id

    @override
    async def heartbeat(self) -> set[str]:
        """Sets heartbeat_at to now on every row this process owns, in one statement"""
        async with self.sessions.begin() as session:
            rows = await session.execute(
                update(TaskOwner)
                .where(TaskOwner.owner == self.owner_id)
                .values(heartbeat_at=func.now())
                .returning(TaskOwner.task_id)
            )
            return set(rows.scalars())

    @override
    async def take_over_dead(self, dead_after_seconds: float) -> list[str]:
        """Moves every row whose heartbeat is too old to this process, in one
        statement, so only one of two racing sweepers wins each row"""
        async with self.sessions.begin() as session:
            rows = await session.execute(
                update(TaskOwner)
                .where(
                    TaskOwner.owner != self.owner_id,
                    TaskOwner.heartbeat_at
                    < func.now() - timedelta(seconds=dead_after_seconds),
                )
                .values(owner=self.owner_id, heartbeat_at=func.now())
                .returning(TaskOwner.task_id)
            )
            return list(rows.scalars())

    @override
    async def take_over_unowned(self, task_id: str, dead_after_seconds: float) -> bool:
        """Inserts the task's row, or takes it over when its heartbeat is too old"""
        async with self.sessions.begin() as session:
            rows = await session.execute(
                insert(TaskOwner)
                .values(task_id=task_id, owner=self.owner_id)
                .on_conflict_do_update(
                    index_elements=[TaskOwner.task_id],
                    set_={"owner": self.owner_id, "heartbeat_at": func.now()},
                    where=TaskOwner.heartbeat_at
                    < func.now() - timedelta(seconds=dead_after_seconds),
                )
                .returning(TaskOwner.task_id)
            )
            return rows.first() is not None

    @override
    async def hand_over_all(self) -> None:
        """Backdates this process's heartbeats by an hour"""
        async with self.sessions.begin() as session:
            await session.execute(
                update(TaskOwner)
                .where(TaskOwner.owner == self.owner_id)
                .values(heartbeat_at=func.now() - timedelta(hours=1))
            )


class MemoryTaskOwners(TaskOwners):
    def __init__(self, rows: dict[str, tuple[str, datetime]] | None = None) -> None:
        """Task owners in a dict of owner and heartbeat by task id, which tests share
        between app instances"""
        super().__init__()
        self.rows = {} if rows is None else rows
        """Each task's owner and last heartbeat, by task id"""

    @override
    async def claim(self, task_id: str) -> None:
        """Sets the task's row to this process, beating now"""
        self.rows[task_id] = (self.owner_id, datetime.now(UTC))

    @override
    async def unclaim(self, task_id: str) -> None:
        """Deletes the task's row where this process is the owner"""
        if await self.owns(task_id):
            del self.rows[task_id]

    @override
    async def owns(self, task_id: str) -> bool:
        """Whether the task's row names this process"""
        return task_id in self.rows and self.rows[task_id][0] == self.owner_id

    @override
    async def heartbeat(self) -> set[str]:
        """Sets the heartbeat of every row this process owns to now"""
        mine = {
            task_id
            for task_id, (owner, _) in self.rows.items()
            if owner == self.owner_id
        }
        for task_id in mine:
            self.rows[task_id] = (self.owner_id, datetime.now(UTC))
        return mine

    @override
    async def take_over_dead(self, dead_after_seconds: float) -> list[str]:
        """Moves every row whose heartbeat is too old to this process"""
        cutoff = datetime.now(UTC) - timedelta(seconds=dead_after_seconds)
        stale = [
            task_id
            for task_id, (owner, heartbeat_at) in self.rows.items()
            if owner != self.owner_id and heartbeat_at < cutoff
        ]
        for task_id in stale:
            self.rows[task_id] = (self.owner_id, datetime.now(UTC))
        return stale

    @override
    async def take_over_unowned(self, task_id: str, dead_after_seconds: float) -> bool:
        """Sets the task's row to this process unless a live owner holds it"""
        cutoff = datetime.now(UTC) - timedelta(seconds=dead_after_seconds)
        if task_id in self.rows and self.rows[task_id][1] >= cutoff:
            return False
        self.rows[task_id] = (self.owner_id, datetime.now(UTC))
        return True

    @override
    async def hand_over_all(self) -> None:
        """Backdates this process's heartbeats by an hour"""
        for task_id, (owner, _) in [*self.rows.items()]:
            if owner == self.owner_id:
                self.rows[task_id] = (owner, datetime.now(UTC) - timedelta(hours=1))
