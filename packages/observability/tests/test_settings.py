import pytest
from pydantic import ValidationError

from observability import ObservabilitySettings


def test_exporters_disabled_by_default():
    obs = ObservabilitySettings(service_name="service")

    assert obs.tracing_enabled is False
    assert obs.metrics_enabled is False


@pytest.mark.parametrize("signal", ["tracing", "metrics"])
def test_enabled_signal_requires_endpoint(signal):
    with pytest.raises(ValidationError, match=f"{signal}_enabled is True"):
        ObservabilitySettings(service_name="service", **{f"{signal}_enabled": True})
