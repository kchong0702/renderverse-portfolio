from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.google import GoogleClient
from src.core.config import GoogleSettings, get_settings
from src.core.exceptions import ServiceException
from src.core.runners import ToolError
from src.features.calendar import token_free_slots
from src.features.calendar.schemas import FreeSlots
from src.features.google import GoogleService
from src.features.settings import SettingsService


class FreeSlotsRequest(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    execute_tool: Literal["free_slots"]
    """A paused run asks for the times the user is free"""

    days: int = Field(ge=1, le=30)
    """How many days from tomorrow to look in"""


async def free_slots(
    factory: async_sessionmaker[AsyncSession],
    client: GoogleClient,
    config: GoogleSettings,
    user_id: UUID,
    request: FreeSlotsRequest,
) -> FreeSlots | ToolError:
    """The times the user is free in the days asked, none when they don't offer free
    slots; its session is closed before Google is called"""
    try:
        async with factory() as session, session.begin():
            google = GoogleService(session, client, config)
            settings = await SettingsService(
                session, google, get_settings().jsearch
            ).get(user_id)
            refresh_token = await google.refresh_token(user_id)
        free = await token_free_slots(
            client,
            config,
            await client.refresh(refresh_token),
            settings.scheduling,
            request.days,
        )
        result = (
            free
            if settings.automation.offer_free_slots
            else free.model_copy(update={"free_slots": []})
        )
    except ServiceException as error:
        result = ToolError(error=error.message)
    return result


__all__ = ["FreeSlotsRequest", "free_slots"]
