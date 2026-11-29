from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.runners import ReadTool, Tool
from src.features.applications.tools.applications import (
    ApplicationsRequest,
    applications,
)


def application_tools(factory: async_sessionmaker[AsyncSession]) -> list[Tool[Any]]:
    """The applications' tools"""
    return [
        ReadTool("applications", ApplicationsRequest, partial(applications, factory))
    ]


__all__ = ["application_tools"]
