from __future__ import annotations

from collections.abc import AsyncIterator
from functools import partial
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry

from src.core.config import DatabaseSettings


def _set_search_path(
    schema_name: str, dbapi_connection: DBAPIConnection, _record: ConnectionPoolEntry
) -> None:
    """Make a new connection work in schema_name"""
    cursor = dbapi_connection.cursor()
    cursor.execute(f'SET search_path TO "{schema_name}"')
    cursor.close()
    dbapi_connection.commit()


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """Create the async engine, whose connections work in ops-api's schema; Supabase's
    session pooler allows prepared statements but ignores a startup search_path"""
    engine = create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        pool_pre_ping=True,
        echo=settings.echo,
    )

    if engine.dialect.name == "postgresql":
        event.listen(
            engine.sync_engine,
            "connect",
            partial(_set_search_path, settings.schema_name),
            insert=True,
        )
    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """One session per request, committed on success and rolled back on error"""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, from the factory the app keeps on its state"""
    async for session in session_scope(request.app.state.session_factory):
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]

__all__ = [
    "SessionDep",
    "create_engine",
    "create_session_factory",
    "get_session",
    "session_scope",
]
