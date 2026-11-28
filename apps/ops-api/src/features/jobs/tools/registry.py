from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.adapters.job_sources import JobSource
from src.core.runners import ReadTool, Tool, WriteTool
from src.features.jobs.schemas import CopyForJobRequest
from src.features.jobs.tools.copy_for_job import copy_for_job
from src.features.jobs.tools.job_run import JobRunRequest, job_run
from src.features.jobs.tools.job_search import JobSearchRequest, job_search
from src.features.jobs.tools.saved_jobs import SavedJobsRequest, saved_jobs

if TYPE_CHECKING:
    from src.app.container import Container


def job_tools(
    factory: async_sessionmaker[AsyncSession],
    source: JobSource,
    container: "Container",
) -> list[Tool[Any]]:
    """The jobs' tools"""
    return [
        WriteTool("job_run", JobRunRequest, job_run),
        ReadTool("job_search", JobSearchRequest, partial(job_search, factory, source)),
        ReadTool("saved_jobs", SavedJobsRequest, partial(saved_jobs, factory)),
        WriteTool("copy_for_job", CopyForJobRequest, partial(copy_for_job, container)),
    ]


__all__ = ["job_tools"]
