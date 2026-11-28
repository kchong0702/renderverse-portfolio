from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.google import GoogleClient
from src.core.config import GoogleSettings
from src.core.runners import ReadTool, Tool
from src.features.inbox.tools.free_slots import FreeSlotsRequest, free_slots
from src.features.inbox.tools.thread import ThreadRequest, thread
from src.features.inbox.tools.threads import ThreadsRequest, threads


def inbox_tools(
    factory: async_sessionmaker[AsyncSession],
    client: GoogleClient,
    config: GoogleSettings,
) -> list[Tool[Any]]:
    """The inbox's tools"""
    return [
        ReadTool("thread", ThreadRequest, partial(thread, factory, client, config)),
        ReadTool("threads", ThreadsRequest, partial(threads, factory, client, config)),
        ReadTool(
            "free_slots", FreeSlotsRequest, partial(free_slots, factory, client, config)
        ),
    ]


__all__ = ["inbox_tools"]
