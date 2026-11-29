from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import override
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, RootModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.ezcareer import ToolRequest
from src.core.logging import get_logger
from src.core.runners.models import AgentToolResult
from src.core.runners.repository import RunRepository

logger = get_logger(__name__)


class ToolError(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    error: str
    """Why ops-api cannot execute the tool, such as No such document"""


@dataclass(frozen=True)
class Tool[Request: BaseModel](ABC):
    name: str
    """The name the harness asks for the tool by, as execute_tool"""

    request: type[Request]
    """The model the tool's request parses into"""

    @abstractmethod
    async def run(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        task_id: str,
        interrupt_id: str,
        request: Request,
    ) -> tuple[BaseModel, str]:
        """The tool's result for the user's parsed request and how it went"""


@dataclass(frozen=True)
class ReadTool[Request: BaseModel](Tool[Request]):
    execute: Callable[[UUID, Request], Awaitable[BaseModel]]
    """Executes a parsed request for its user and returns the tool result"""

    @override
    async def run(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        task_id: str,
        interrupt_id: str,
        request: Request,
    ) -> tuple[BaseModel, str]:
        """The read's result: refused on a ToolError, else executed"""
        result = await self.execute(user_id, request)
        return result, "refused" if isinstance(result, ToolError) else "executed"


@dataclass(frozen=True)
class WriteTool[Request: BaseModel](Tool[Request]):
    execute: Callable[[AsyncSession, UUID, Request], Awaitable[BaseModel]]
    """Makes the write on the session, which commits it with the result kept under
    the request's interrupt; a ToolError rolls it back"""

    @override
    async def run(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        task_id: str,
        interrupt_id: str,
        request: Request,
    ) -> tuple[BaseModel, str]:
        """The result kept for the interrupt as repeated, or the result of making the
        write and keeping it in the same transaction"""
        async with sessions() as session:
            if kept := await session.get(AgentToolResult, interrupt_id):
                return RootModel[dict[str, JsonValue]](kept.result), "repeated"
            result = await self.execute(session, user_id, request)
            if isinstance(result, ToolError):
                await session.rollback()
                return result, "refused"
            session.add(
                AgentToolResult(
                    user_id=user_id,
                    interrupt_id=interrupt_id,
                    task_id=task_id,
                    tool=self.name,
                    result=result.model_dump(mode="json", by_alias=True),
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                kept = await session.get(AgentToolResult, interrupt_id)
                if kept is None:
                    raise
                return RootModel[dict[str, JsonValue]](kept.result), "repeated"
        return result, "executed"


class ToolExecutor:
    def __init__(
        self,
        tools: Sequence[Tool[BaseModel]],
        sessions: async_sessionmaker[AsyncSession],
    ):
        """Execute every feature's tools by name; ValueError when two register the
        same name"""
        names = Counter(tool.name for tool in tools)
        if repeated := [name for name, count in names.items() if count > 1]:
            raise ValueError(f"Tools registered twice: {repeated}")
        self._tools = {tool.name: tool for tool in tools}
        """Each tool by the name a paused run asks for it by"""

        self._sessions = sessions
        """Sessions a write and its kept result commit on"""

    async def execute(
        self, user_id: UUID, task_id: str, interrupt_id: str, request: ToolRequest
    ) -> BaseModel:
        """The tool result a paused task resumes with; ToolError for an unknown tool, a
        malformed request or a tool that raised"""
        match self._tools.get(request.execute_tool):
            case None:
                result = ToolError(error=f"Ops has no {request.execute_tool} tool")
                outcome = "unknown"
            case tool:
                try:
                    parsed = tool.request.model_validate(request.model_dump())
                except ValidationError as error:
                    result = ToolError(error=str(error))
                    outcome = "malformed"
                else:
                    try:
                        result, outcome = await tool.run(
                            self._sessions, user_id, task_id, interrupt_id, parsed
                        )
                    except Exception:
                        logger.exception(
                            "tool_failed",
                            tool=request.execute_tool,
                            user_id=str(user_id),
                            task_id=task_id,
                        )
                        result = ToolError(
                            error=f"Ops failed to execute {request.execute_tool}"
                        )
                        outcome = "failed"
        logger.info(
            "tool_execution",
            tool=request.execute_tool,
            user_id=str(user_id),
            outcome=outcome,
        )
        return result

    async def delete_task_results(self, task_id: str) -> None:
        """Delete the write results kept for the task, once its run has ended"""
        async with self._sessions() as session, session.begin():
            await RunRepository(session).delete_tool_results(task_id)


__all__ = ["ReadTool", "Tool", "ToolError", "ToolExecutor", "WriteTool"]
