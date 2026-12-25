import argparse
import asyncio
import json
import os
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from observability.logging import configure_logging
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import JsonValue, RootModel, TypeAdapter
from pydantic_core import to_jsonable_python

from src.agents import register_harness_profiles
from src.app.container import Container
from src.core.config import Settings, get_settings, reload_settings

RunWorkflow = Callable[[object], Awaitable[object]]
"""Runs one workflow on one task, returning its output"""

CONTAINER = Container()
"""Builds each workflow's graph the first time a probe runs it"""


async def _run_graph(name: str, task: object) -> object:
    """Runs the graph served as name on the task on a thread of its own, answering each
    tool call from tool_results: a list's next item, or one value for every call"""
    [graph] = [e.graph for e in CONTAINER.executables() if e.name == name]
    fields = TypeAdapter(dict[str, JsonValue]).validate_python(task)
    results = TypeAdapter(dict[str, JsonValue]).validate_python(
        fields.pop("tool_results", {})
    )
    calls: Counter[str] = Counter()
    run: RunnableConfig = {"configurable": {"thread_id": str(uuid4())}}
    graph_input = graph.get_input_schema().model_validate(fields)
    result = await graph.ainvoke(
        graph_input.root if isinstance(graph_input, RootModel) else graph_input, run
    )
    while interrupts := result.get("__interrupt__"):
        answers = {}
        for request in interrupts:
            asked = (
                request.value.get("execute_tool")
                if isinstance(request.value, dict)
                else None
            )
            if not isinstance(asked, str) or asked not in results:
                raise ValueError(f"The task has no tool result for {request.value!r}")
            given = results[asked]
            answers[request.id] = (
                given[calls[asked]] if isinstance(given, list) else given
            )
            calls[asked] += 1
        result = await graph.ainvoke(Command(resume=answers), run)
    return result


WORKFLOWS: dict[str, RunWorkflow] = {
    "analyse-job": partial(_run_graph, "analyse-job"),
    "find-jobs": partial(_run_graph, "find-jobs"),
    "career-consultant": partial(_run_graph, "career-consultant"),
    "import-resume": partial(_run_graph, "import-resume"),
    "triage-email": partial(_run_graph, "triage-email"),
    "draft-reply": partial(_run_graph, "draft-reply"),
}
"""Every workflow a probe can run, by name"""


def harness_hash(settings: Settings) -> str:
    """Sha256 of the harness the settings name: every file of every agent folder
    and every graph's harness folder, and the harness profiles file, with its path"""
    roots = [agent.path.parent for agent in settings.agents]
    roots += [profile.folder for profile in settings.graph_profiles]
    files = [
        path for root in roots for path in sorted(root.rglob("*")) if path.is_file()
    ]
    digest = sha256()
    for path in [*files, settings.harness_profiles]:
        digest.update(str(path).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _trace(spans: Sequence[ReadableSpan]) -> dict:
    """The run's tool calls and check rounds, in the order they ran"""
    spans = sorted(spans, key=lambda span: span.start_time or 0)
    return {
        "tool_calls": [
            {
                "name": span.name,
                "input": span.attributes.get("input.value"),
                "output": span.attributes.get("output.value"),
            }
            for span in spans
            if span.attributes.get("openinference.span.kind") == "TOOL"
        ],
        "check_rounds": [
            json.loads(span.attributes["check.errors"])
            for span in spans
            if "check.errors" in span.attributes
        ],
    }


async def probe(workflow: RunWorkflow, task: object) -> dict:
    """Runs a workflow once with the current settings and returns its output, or
    why it failed, with the harness hash and the trace"""
    register_harness_profiles(get_settings().harness_profiles)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        output, error = to_jsonable_python(await workflow(task)), None
    except Exception as failure:  # noqa: BLE001
        output, error = None, f"{type(failure).__name__}: {failure}"
    finally:
        instrumentor.uninstrument()
    return {
        "harness_hash": harness_hash(reload_settings()),
        "output": output,
        "error": error,
        "trace": _trace(exporter.get_finished_spans()),
    }


def main(argv: Sequence[str] | None = None) -> None:
    """Runs one workflow on one task with a candidate harness and writes the result
    as JSON"""
    parser = argparse.ArgumentParser(prog="python -m scripts.probe")
    parser.add_argument("--workflow", required=True, choices=sorted(WORKFLOWS))
    parser.add_argument(
        "--task",
        required=True,
        type=Path,
        help="the workflow's input as JSON, with each tool's result under tool_results",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="a candidate config.toml; the app's own when left out",
    )
    parser.add_argument(
        "--out", type=Path, help="where to write the result; stdout when left out"
    )
    args = parser.parse_args(argv)
    if args.config:
        os.environ["EZCAREER_HARNESS_CONFIG"] = str(args.config.resolve())
    os.environ["EZCAREER_HARNESS_STORES"] = "memory"
    settings = reload_settings()
    configure_logging(settings.observability, settings.app.env)
    result = asyncio.run(
        probe(WORKFLOWS[args.workflow], json.loads(args.task.read_text()))
    )
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
