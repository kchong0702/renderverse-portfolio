import asyncio
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import text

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
async def schema() -> AsyncIterator[str]:
    """A schema name of its own, dropped after the test"""
    settings = DatabaseSettings(
        url=SecretStr(DATABASE_URL), schema_name=f"migrate_{uuid4().hex[:8]}"
    )
    engine = create_engine(settings)
    yield settings.schema_name
    async with engine.begin() as connection:
        await connection.execute(
            text(f'DROP SCHEMA IF EXISTS "{settings.schema_name}" CASCADE')
        )
    await engine.dispose()


async def test_two_upgrades_at_once_on_an_empty_database_both_succeed(schema):
    results = await asyncio.gather(_upgrade(schema), _upgrade(schema))

    assert [code for code, _ in results] == [0, 0], [err for _, err in results]
