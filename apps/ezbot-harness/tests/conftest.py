import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # Settings cached by app modules must never export telemetry from tests,
    # whatever .env or config.toml enable
    os.environ["EZBOT_OBSERVABILITY__TRACING_ENABLED"] = "false"
    os.environ["EZBOT_OBSERVABILITY__METRICS_ENABLED"] = "false"


@pytest.fixture
def isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's .env and shell EZBOT_* overrides out of tests"""
    for key in list(os.environ):
        if key.startswith("EZBOT_"):
            monkeypatch.delenv(key)
