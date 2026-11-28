from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue

from src.clients.ezcareer import EzcareerClient, RunMetadata, ToolRequest
from src.core.runners.tools import ToolExecutor


class WorkflowRunner:
    def __init__(self, ezcareer: EzcareerClient, tools: ToolExecutor):
        """Run the harness's workflows for a user, executing the tools they pause on"""
        self._ezcareer = ezcareer
        """The harness"""

        self._tools = tools
        """What executes the tools a workflow pauses on"""

    async def run_workflow(
        self,
        user_id: UUID,
        workflow: str,
        data: BaseModel,
        metadata: RunMetadata | None,
    ) -> JsonValue:
        """The workflow's output once it ran to its end on a thread of its own;
        ServiceUnavailable when it asks for input, AgentRunFailed when it fails"""
        asked: set[str] = set()

        async def execute(
            task_id: str, interrupt_id: str, request: ToolRequest
        ) -> BaseModel:
            """Execute the tool for the user, noting its task to delete results after"""
            asked.add(task_id)
            return await self._tools.execute(user_id, task_id, interrupt_id, request)

        try:
            return await self._ezcareer.run_workflow(
                workflow,
                user_id=user_id,
                context_id=f"{user_id}:{uuid4()}",
                data=data,
                metadata=metadata,
                execute_tool=execute,
            )
        finally:
            for task_id in asked:
                await self._tools.delete_task_results(task_id)


__all__ = ["WorkflowRunner"]
