import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # Settings cached by app modules must never export telemetry from tests,
    # whatever .env or config.toml enable
    os.environ["ARTIFACT_SERVICE_OBSERVABILITY__TRACING_ENABLED"] = "false"
    os.environ["ARTIFACT_SERVICE_OBSERVABILITY__METRICS_ENABLED"] = "false"


@pytest.fixture
def isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's .env and shell ARTIFACT_SERVICE_* overrides out of tests"""
    for key in list(os.environ):
        if key.startswith("ARTIFACT_SERVICE_"):
            monkeypatch.delenv(key)
