from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.adapters.event_streams.run_event_stream.postgres import PostgresRunEventStream
from src.adapters.event_streams.run_event_stream.protocol import RunEventStream
from src.adapters.event_streams.run_event_stream.valkey import ValkeyRunEventStream
from src.core.config import DatabaseSettings, EzcareerSettings, ValkeySettings


def create_run_event_stream(
    sessions: async_sessionmaker[AsyncSession],
    settings: EzcareerSettings,
    database: DatabaseSettings,
    valkey: ValkeySettings,
) -> RunEventStream:
    """The run event stream settings.event_stream names"""
    match settings.event_stream:
        case "postgres":
            return PostgresRunEventStream(
                sessions,
                settings,
                (database.listen_url or database.url).get_secret_value(),
            )
        case "valkey":
            return ValkeyRunEventStream(valkey.url.get_secret_value(), settings)


__all__ = ["create_run_event_stream"]
