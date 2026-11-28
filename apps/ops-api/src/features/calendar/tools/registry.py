from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.google import GoogleClient
from src.core.config import GoogleSettings
from src.core.runners import ReadTool, Tool
from src.features.calendar.tools.events import EventsRequest, events


def calendar_tools(
    factory: async_sessionmaker[AsyncSession],
    client: GoogleClient,
    config: GoogleSettings,
) -> list[Tool[Any]]:
    """The calendar's tools"""
    return [ReadTool("events", EventsRequest, partial(events, factory, client, config))]


__all__ = ["calendar_tools"]
