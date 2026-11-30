import asyncio
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import DatabaseSettings
from src.infrastructure.stores import create_engine

DATABASE_URL = os.environ.get("EZCAREER_HARNESS_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="EZCAREER_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


async def _upgrade(schema: str) -> tuple[int | None, str]:
    """Run `alembic upgrade head` on the schema, giving its exit code and stderr"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        cwd=Path(__file__).parents[2],
        env={
            **os.environ,
            "EZCAREER_HARNESS_DATABASE__URL": DATABASE_URL,
            "EZCAREER_HARNESS_DATABASE__SCHEMA_NAME": schema,
        },
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    return process.returncode, stderr.decode()


@pytest.fixture
async def schema() -> AsyncIterator[tuple[str, AsyncEngine]]:
    """A schema of its own, dropped after the test, with an engine working in it"""
    settings = DatabaseSettings(
        url=SecretStr(DATABASE_URL), schema_name=f"migrate_{uuid4().hex[:8]}"
    )
    engine = create_engine(settings)
    yield settings.schema_name, engine
    async with engine.begin() as connection:
        await connection.execute(
            text(f'DROP SCHEMA IF EXISTS "{settings.schema_name}" CASCADE')
        )
    await engine.dispose()


async def test_two_upgrades_at_once_on_an_empty_database_both_succeed(schema):
    name, _ = schema

    results = await asyncio.gather(_upgrade(name), _upgrade(name))

    assert [code for code, _ in results] == [0, 0], [err for _, err in results]


async def test_upgrade_leaves_a_database_newer_than_its_migrations_as_it_is(schema):
    name, engine = schema
    assert (await _upgrade(name))[0] == 0
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE alembic_version SET version_num = 'f00dfeedbeef'")
        )

    code, stderr = await _upgrade(name)

    async with engine.connect() as connection:
        after = await connection.scalar(text("SELECT version_num FROM alembic_version"))
    assert code == 0, stderr
    assert "Not upgrading: the database is at f00dfeedbeef" in stderr
    assert after == "f00dfeedbeef"
