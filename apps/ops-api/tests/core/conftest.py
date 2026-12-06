import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from src.adapters.event_streams import PostgresRunEventStream
from src.core.auth.models import User
from src.core.config import DatabaseSettings, EzcareerSettings
from src.db import models  # noqa: F401
from src.db.base import Base
from src.db.session import create_engine, create_session_factory
from tests.conftest import sqlite_engine

DATABASE_URL = os.environ.get("OPS_API_TEST_DATABASE_URL", "")

needs_postgres = [
    pytest.mark.postgres,
    pytest.mark.skipif(not DATABASE_URL, reason="OPS_API_TEST_DATABASE_URL is not set"),
]


def postgres_engine() -> AsyncEngine:
    """An engine on the test database, working in ops-api's schema"""
    return create_engine(DatabaseSettings(url=SecretStr(DATABASE_URL)))


def postgres_event_stream(
    engine: AsyncEngine, settings: EzcareerSettings
) -> PostgresRunEventStream:
    """A run event stream of its own, like one more ops-api process's"""
    return PostgresRunEventStream(
        create_session_factory(engine), settings, DATABASE_URL
    )


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """An engine on the test database, disposed after the test"""
    engine = postgres_engine()
    yield engine
    await engine.dispose()


@pytest.fixture
async def postgres_user(engine: AsyncEngine) -> AsyncIterator[UUID]:
    """A user in the test database, deleted with their runs after the test"""
    factory = create_session_factory(engine)
    user_id = uuid4()
    async with factory() as session, session.begin():
        session.add(User(id=user_id, email=f"{user_id}@example.com"))
    yield user_id
    async with factory() as session, session.begin():
        await session.execute(delete(User).where(User.id == user_id))


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions on a fresh SQLite database file with every table, each session on a
    connection of its own"""
    engine = sqlite_engine(f"{tmp_path}/ops.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield create_session_factory(engine)
    await engine.dispose()
