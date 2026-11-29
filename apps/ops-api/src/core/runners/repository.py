from datetime import timedelta

from sqlalchemy import delete, func, select, update

from src.core.runners.enums import AgentRunStatus
from src.core.runners.models import AgentRun, AgentToolResult
from src.db.base import utcnow
from src.db.repository import Repository


class RunRepository(Repository):
    async def lock_thread(self, thread_id: str) -> None:
        """Hold the thread's advisory lock until the transaction ends"""
        await self._session.execute(
            select(func.pg_advisory_xact_lock(func.hashtext(thread_id)))
        )

    async def get_thread_run(self, thread_id: str) -> AgentRun | None:
        """The thread's run, the one it kept from its last turn"""
        return await self._session.scalar(
            select(AgentRun).where(AgentRun.thread_id == thread_id)
        )

    async def delete_thread_runs(self, thread_id: str) -> None:
        """Delete the thread's runs with their events"""
        await self._session.execute(
            delete(AgentRun).where(AgentRun.thread_id == thread_id)
        )

    async def update_task(self, run_id: str, owner: str, task_id: str) -> bool:
        """Set the A2A task the run follows; False when owner no longer owns it"""
        return (
            await self._session.scalar(
                update(AgentRun)
                .where(AgentRun.id == run_id, AgentRun.owner == owner)
                .values(task_id=task_id)
                .returning(AgentRun.id)
            )
        ) is not None

    async def update_status(
        self, run_id: str, owner: str, status: AgentRunStatus, task_id: str | None
    ) -> bool:
        """End the run with status and the A2A task it ran; False when owner no
        longer owns it"""
        return (
            await self._session.scalar(
                update(AgentRun)
                .where(AgentRun.id == run_id, AgentRun.owner == owner)
                .values(status=status, task_id=task_id, finished_at=utcnow())
                .returning(AgentRun.id)
            )
        ) is not None

    async def delete_tool_results(self, task_id: str) -> None:
        """Delete the write results kept for the task"""
        await self._session.execute(
            delete(AgentToolResult).where(AgentToolResult.task_id == task_id)
        )

    async def update_heartbeats(
        self, owner: str, behind: timedelta = timedelta()
    ) -> set[str]:
        """Set the heartbeat of owner's running runs to the database's now less
        behind, returning their ids"""
        return set(
            (
                await self._session.scalars(
                    update(AgentRun)
                    .where(
                        AgentRun.owner == owner,
                        AgentRun.status == AgentRunStatus.RUNNING,
                    )
                    .values(heartbeat_at=func.now() - behind)
                    .returning(AgentRun.id)
                )
            ).all()
        )

    async def claim_dead_runs(
        self, owner: str, dead_after: timedelta
    ) -> list[AgentRun]:
        """Give owner every running run whose heartbeat is over dead_after old"""
        return list(
            (
                await self._session.scalars(
                    update(AgentRun)
                    .where(
                        AgentRun.status == AgentRunStatus.RUNNING,
                        AgentRun.owner.is_distinct_from(owner),
                        AgentRun.heartbeat_at < func.now() - dead_after,
                    )
                    .values(owner=owner, heartbeat_at=func.now())
                    .returning(AgentRun)
                )
            ).all()
        )


__all__ = ["RunRepository"]
