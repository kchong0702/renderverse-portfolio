from __future__ import annotations

from typing import Literal

from observability.settings import ObservabilitySettings

Signal = Literal["traces", "metrics"]


def build_endpoint(obs: ObservabilitySettings, signal: Signal) -> str:
    """Build the OTLP HTTP endpoint for a signal from the configured base endpoint"""
    endpoint = str(obs.otlp_endpoint).rstrip("/")
    suffix = f"/v1/{signal}"
    if not endpoint.endswith(suffix):
        endpoint = f"{endpoint}{suffix}"
    return endpoint


def parse_headers(obs: ObservabilitySettings) -> dict[str, str] | None:
    """Parse OTLP header from config"""
    if obs.otlp_headers is None:
        return None
    raw = obs.otlp_headers.get_secret_value().strip()
    if not raw:
        return None
    headers: dict[str, str] = {}
    for pair in raw.split(","):
        key, _, value = pair.partition("=")
        key, value = key.strip(), value.strip()
        if key:
            headers[key] = value
    return headers or None


__all__ = ["build_endpoint", "parse_headers"]
