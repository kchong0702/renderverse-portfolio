import json
import os
from collections.abc import Iterator, Sequence
from typing import Any, override

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.util._once import Once
from pydantic import Field

from src.agents import register_harness_profiles
from src.core.config import get_settings


class ScriptedChatModel(BaseChatModel):
    replies: list[AIMessage]
    requests: list[list[BaseMessage]] = Field(default_factory=list)
    offered_tools: list[set[str]] = Field(default_factory=list)
    tool_descriptions: dict[str, str] = Field(default_factory=dict)
    model_name: str = "glm-5.3"
    provider: str = "openai"
    answer_name: str | None = None

    @property
    @override
    def _llm_type(self) -> str:
        return "scripted"

    @override
    def _get_ls_params(self, stop: list[str] | None = None, **kwargs: Any) -> Any:
        return {"ls_provider": self.provider, "ls_model_name": self.model_name}

    @override
    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        functions = [convert_to_openai_tool(tool)["function"] for tool in tools]
        self.offered_tools.append({function["name"] for function in functions})
        self.tool_descriptions.update(
            {
                function["name"]: function.get("description", "")
                for function in functions
            }
        )
        if response_format := kwargs.get("response_format"):
            self.answer_name = response_format["json_schema"]["name"]
        return self

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.requests.append(messages)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if [call["name"] for call in reply.tool_calls] == [self.answer_name]:
            reply = AIMessage(json.dumps(reply.tool_calls[0]["args"]))
        return ChatResult(generations=[ChatGeneration(message=reply)])


def pytest_configure(config: pytest.Config) -> None:
    os.environ["EZCAREER_HARNESS_OBSERVABILITY__TRACING_ENABLED"] = "false"
    os.environ["EZCAREER_HARNESS_OBSERVABILITY__METRICS_ENABLED"] = "false"
    os.environ["EZCAREER_HARNESS_STORES"] = "memory"
    register_harness_profiles(get_settings().harness_profiles)


@pytest.fixture
def isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's .env and shell EZCAREER_HARNESS_* overrides out of tests"""
    for key in list(os.environ):
        if key.startswith("EZCAREER_HARNESS_"):
            monkeypatch.delenv(key)


@pytest.fixture(autouse=True)
def _reset_tracing() -> Iterator[None]:
    yield
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE = Once()


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """The spans that requests, LangChain and LangGraph record during the test"""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    LangChainInstrumentor().instrument()
    yield exporter
    LangChainInstrumentor().uninstrument()
