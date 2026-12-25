import os

import pytest
from pydantic import SecretStr
from sqlalchemy import text

from src.core.config import DatabaseSettings
from src.db import create_engine
from src.infrastructure.stores import create_pool

DATABASE_URL = os.environ.get("EZCAREER_HARNESS_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="EZCAREER_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SETTINGS = DatabaseSettings(url=SecretStr(DATABASE_URL), schema_name="public")


async def _close_other_connections() -> None:
    """Close every other session on the server, as Supabase's pooler does to idle
    ones"""
    engine = create_engine(SETTINGS)
    async with engine.connect() as connection:
        await connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE pid <> pg_backend_pid() AND datname = current_database()"
            )
        )
    await engine.dispose()


async def test_the_engine_replaces_a_connection_the_server_closed():
    engine = create_engine(SETTINGS)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

        await _close_other_connections()

        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT 1")) == 1
    finally:
        await engine.dispose()


async def test_the_pool_replaces_a_connection_the_server_closed():
    pool = create_pool(SETTINGS)
    await pool.open(wait=True)
    try:
        async with pool.connection() as connection:
            await connection.execute("SELECT 1")

        await _close_other_connections()

        async with pool.connection() as connection:
            row = await (await connection.execute("SELECT 1 AS one")).fetchone()
        assert row == {"one": 1}
    finally:
        await pool.close(timeout=1)
