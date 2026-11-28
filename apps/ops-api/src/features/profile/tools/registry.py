from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.runners import ReadTool, Tool, WriteTool
from src.features.profile.profile_edits import ProfileEdits
from src.features.profile.tools.profile_sync import ProfileSyncRequest, profile_sync
from src.features.profile.tools.profile_update import (
    ProfileUpdateRequest,
    profile_update,
)


def profile_tools(factory: async_sessionmaker[AsyncSession]) -> list[Tool[Any]]:
    """The profile edits' tools"""
    edits = ProfileEdits(factory)
    return [
        ReadTool("profile_sync", ProfileSyncRequest, partial(profile_sync, edits)),
        WriteTool("profile_update", ProfileUpdateRequest, profile_update),
    ]


__all__ = ["profile_tools"]
