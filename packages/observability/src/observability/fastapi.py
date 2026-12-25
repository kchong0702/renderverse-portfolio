from __future__ import annotations

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor


def instrument_fastapi(app: FastAPI, *untraced_urls: str) -> None:
    """Trace the app's requests, continuing the caller's trace. Health checks and URLs
    matching an untraced_urls regex are left out"""
    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls=",".join(("/health", *untraced_urls)),
        exclude_spans=["receive", "send"],
    )


__all__ = ["instrument_fastapi"]
