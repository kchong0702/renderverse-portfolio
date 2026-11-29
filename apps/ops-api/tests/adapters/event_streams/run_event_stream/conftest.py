import os

import pytest

from tests.core.conftest import engine, factory, postgres_user

VALKEY_URL = os.environ.get("OPS_API_TEST_VALKEY_URL", "")

needs_valkey = [
    pytest.mark.valkey,
    pytest.mark.skipif(not VALKEY_URL, reason="OPS_API_TEST_VALKEY_URL is not set"),
]

__all__ = ["VALKEY_URL", "engine", "factory", "needs_valkey", "postgres_user"]
