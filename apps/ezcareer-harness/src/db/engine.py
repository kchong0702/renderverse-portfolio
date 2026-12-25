from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import DatabaseSettings


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """An async SQLAlchemy engine, for the A2A task store and event stream and the
    task owners, working in the harness's schema; Supabase's session pooler ignores a
    startup search_path and closes idle connections, so each is checked before use"""
    engine = create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        max_overflow=0,
        pool_pre_ping=True,
    )

    @event.listens_for(engine.sync_engine, "connect", insert=True)
    def _set_search_path(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f'SET search_path TO "{settings.schema_name}"')
        cursor.close()
        dbapi_connection.commit()

    return engine


__all__ = ["create_engine"]
