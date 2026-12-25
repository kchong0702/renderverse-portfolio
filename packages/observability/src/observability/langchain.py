from __future__ import annotations

from openinference.instrumentation import TraceConfig
from openinference.instrumentation.langchain import LangChainInstrumentor

from observability.settings import LangChainObservabilitySettings


def instrument_langchain(obs: LangChainObservabilitySettings) -> None:
    """Trace LangChain and LangGraph runs when tracing and the instrumentation are
    enabled. Call it after configure_observability"""
    if obs.tracing_enabled and "langchain" in obs.instrumentations:
        LangChainInstrumentor().instrument(
            config=TraceConfig(**obs.trace_redaction.model_dump())
        )


__all__ = ["instrument_langchain"]
