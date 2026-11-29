import json
from pathlib import Path

import pytest
import respx
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from src.app.container import Container
from src.core.config import get_settings, reload_settings
from src.core.errors import ExecuteError
from src.features.analyse_job import build_graph
from src.infrastructure.observability import tracing
from src.infrastructure.observability.instrumentation import instrument
from tests.conftest import ScriptedChatModel

URL = "https://jobs.example.com/acme/senior-backend"
POSTING = (Path(__file__).parent / "fixtures" / "posting.html").read_text()
INPUT = {
    "url": URL,
    "profile_facts": [
        {
            "id": "acme",
            "text": "Backend engineer at Initech, Python and Django",
            "start": "2018-01",
            "end": "present",
        },
    ],
    "preferences": {"work_modes": ["remote"]},
}


def _call(name: str, **args) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}]
    )


def _answer(python_text: str) -> AIMessage:
    return _call(
        "JobRequirements",
        requirements=[
            {
                "text": python_text,
                "importance": "required",
                "line_ids": [6],
                "match": "met",
                "fact_ids": ["fact:acme"],
                "reason": "Python at Initech since 2018.",
            },
            {
                "text": "Kubernetes",
                "importance": "nice_to_have",
                "line_ids": [10],
                "match": "not_met",
                "fact_ids": [],
                "reason": "No fact mentions Kubernetes.",
            },
        ],
        terms={"min_years": {"value": 5, "line_ids": [6]}},
    )


def _scripted(*answers: AIMessage) -> ScriptedChatModel:
    return ScriptedChatModel(
        replies=[
            _call("read_file", file_path="/analyse-job/SKILL.md"),
            _call("read_profile_facts"),
            *answers,
        ]
    )


@pytest.fixture
def posting():
    with respx.mock:
        respx.get(URL).respond(200, html=POSTING)
        yield


async def test_check_errors_go_back_and_the_fixed_answer_is_scored(posting):
    model = _scripted(
        _answer("Five years of Python"), _answer("5+ years of Python in production")
    )

    result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
        INPUT
    )

    analysis = result["analysis"]
    assert analysis.fit == 67
    assert [(f.kind.value, f.passed) for f in analysis.filters] == [("years", True)]
    feedback = [m.text for m in model.requests[-1] if isinstance(m, HumanMessage)]
    assert "not_verbatim" in feedback[-1]
    facts = next(
        m.text
        for m in model.requests[-1]
        if isinstance(m, ToolMessage) and m.name == "read_profile_facts"
    )
    assert facts.startswith("fact:acme  (2018-01 to present) Backend engineer")


async def test_posting_reaches_the_agent_as_untrusted_numbered_lines(posting):
    model = _scripted(_answer("5+ years of Python in production"))

    await build_graph(Container().job_analyst.agent(model=model)).ainvoke(INPUT)

    prompt = model.requests[0][1].text
    assert '<posting untrusted source="link">' in prompt
    assert "[6] 5+ years of Python in production" in prompt


async def test_an_agent_that_never_cites_correctly_hits_the_recursion_limit(
    posting,
):
    model = _scripted(_answer("Five years of Python"))

    with pytest.raises(GraphRecursionError):
        await build_graph(Container().job_analyst.agent(model=model)).ainvoke(INPUT)


async def test_a_missing_posting_fails_the_flow():
    with respx.mock:
        respx.get(URL).respond(404)
        with pytest.raises(ExecuteError, match="Couldn't fetch the posting"):
            await build_graph(Container().job_analyst.agent(model=_scripted())).ainvoke(
                INPUT
            )


async def test_a_refused_fetch_asks_for_the_posting_text():
    with respx.mock:
        respx.get(URL).respond(429)
        with pytest.raises(ExecuteError, match="Paste the posting's text instead"):
            await build_graph(Container().job_analyst.agent(model=_scripted())).ainvoke(
                INPUT
            )


async def test_a_pasted_posting_is_analysed_without_a_fetch():
    text = "Senior Backend Engineer at Acme\n\n5+ years of Python in production"
    model = _scripted(
        _call(
            "JobRequirements",
            requirements=[
                {
                    "text": "5+ years of Python in production",
                    "importance": "required",
                    "line_ids": [2],
                    "match": "met",
                    "fact_ids": ["fact:acme"],
                    "reason": "Python at Initech since 2018.",
                }
            ],
        )
    )

    with respx.mock:
        result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
            {**INPUT, "url": None, "posting_text": text}
        )

    analysis = result["analysis"]
    assert analysis.url is None
    assert [line.text for line in analysis.posting_lines] == [
        "Senior Backend Engineer at Acme",
        "5+ years of Python in production",
    ]


async def test_a_page_that_isnt_a_posting_asks_for_the_posting_text(posting):
    model = _scripted(_call("JobRequirements", not_a_posting=True))

    with pytest.raises(ExecuteError, match="isn't a job posting. Paste the posting's"):
        await build_graph(Container().job_analyst.agent(model=model)).ainvoke(INPUT)


async def test_pasted_text_that_isnt_a_posting_fails_the_flow():
    model = _scripted(_call("JobRequirements", not_a_posting=True))

    with respx.mock, pytest.raises(ExecuteError, match="pasted text isn't a job"):
        await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
            {**INPUT, "url": None, "posting_text": "Sign in to see this job"}
        )


async def test_an_answer_without_requirements_is_refused(posting):
    model = _scripted(
        _call("JobRequirements", requirements=[]),
        _answer("5+ years of Python in production"),
    )

    result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
        INPUT
    )

    assert result["analysis"].fit == 67
    assert any(
        "at least one requirement" in m.text
        for m in model.requests[-1]
        if isinstance(m, ToolMessage)
    )


async def test_a_posting_needs_a_link_or_a_text():
    with pytest.raises(ValueError, match="url, its text, or both"):
        await build_graph(Container().job_analyst.agent(model=_scripted())).ainvoke(
            INPUT | {"url": None}
        )


async def test_a_link_and_pasted_text_both_reach_the_agent_numbered_on(posting):
    model = _scripted(
        _answer("5+ years of Python in production"),
    )

    result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
        INPUT | {"posting_text": "Visa sponsorship available\n\nApply by Friday"}
    )

    prompt = model.requests[0][1].text
    page_lines = len(result["analysis"].posting_lines) - 2
    assert '<posting untrusted source="link">' in prompt
    assert '<posting untrusted source="pasted">' in prompt
    assert f"[{page_lines + 1}] Visa sponsorship available" in prompt
    assert [line.text for line in result["analysis"].posting_lines[-2:]] == [
        "Visa sponsorship available",
        "Apply by Friday",
    ]
    assert result["analysis"].url == URL


async def test_a_failed_fetch_carries_on_with_the_pasted_text():
    text = "Senior Backend Engineer at Acme\n\n5+ years of Python in production"
    model = _scripted(
        _call(
            "JobRequirements",
            requirements=[
                {
                    "text": "5+ years of Python in production",
                    "importance": "required",
                    "line_ids": [2],
                    "match": "met",
                    "fact_ids": ["fact:acme"],
                    "reason": "Python at Initech since 2018.",
                }
            ],
        )
    )

    with respx.mock:
        respx.get(URL).respond(429)
        result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
            INPUT | {"posting_text": text}
        )

    prompt = model.requests[0][1].text
    assert 'source="link"' not in prompt
    assert [line.id for line in result["analysis"].posting_lines] == [1, 2]


async def test_neither_a_page_nor_pasted_text_that_is_a_posting_fails_the_flow(
    posting,
):
    model = _scripted(_call("JobRequirements", not_a_posting=True))

    with pytest.raises(ExecuteError, match="Neither the page at that link"):
        await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
            INPUT | {"posting_text": "Sign in to see this job"}
        )


async def test_trace_records_the_agent_hash_check_rounds_and_tool_calls(
    posting, make_settings, span_exporters
):
    instrument(
        make_settings(
            tracing_enabled=True,
            otlp_endpoint="http://collector:4318",
            instrumentations=["langchain"],
        )
    )
    model = _scripted(
        _answer("Five years of Python"), _answer("5+ years of Python in production")
    )

    await build_graph(Container().job_analyst.agent(model=model)).ainvoke(INPUT)
    tracing.shutdown_tracing()

    [exporter] = span_exporters
    checks = [s for s in exporter.spans if s.name == "check"]
    assert [s.attributes["check.error_count"] for s in checks] == [1, 0]
    assert json.loads(checks[0].attributes["check.errors"])[0]["rule"] == (
        "not_verbatim"
    )
    assert {s.context.trace_id for s in exporter.spans} == {checks[0].context.trace_id}
    assert Container().registry()["job-analyst"].hash in {
        json.loads(s.attributes["metadata"]).get("agent_hash")
        for s in exporter.spans
        if "metadata" in s.attributes
    }
    assert "read_profile_facts" in {s.name for s in exporter.spans}


async def test_candidate_configurations_without_the_check_take_the_first_answer(
    posting, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settings = get_settings()
    configurations = tmp_path / "configurations.yaml"
    configurations.write_text(
        settings.graph_profile("analyse-job")
        .path.read_text()
        .replace("[citations]", "[]")
    )
    [agent] = [a for a in settings.agents if a.name == "job-analyst"]
    config = tmp_path / "config.toml"
    config.write_text(
        f'[models]\n{agent.family} = ["{agent.model}"]\n\n'
        f'[[agents]]\nname = "job-analyst"\npath = "{agent.path}"\n'
        f'family = "{agent.family}"\nmodel = "{agent.model}"\n\n'
        f'[[graph_profiles]]\nname = "analyse-job"\npath = "{configurations}"\n'
    )
    monkeypatch.setenv("EZCAREER_HARNESS_CONFIG", str(config))
    reload_settings()
    model = _scripted(
        _answer("Five years of Python"), _answer("5+ years of Python in production")
    )

    result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
        INPUT
    )
    monkeypatch.undo()
    reload_settings()

    assert result["analysis"].requirements[0].text == "Five years of Python"
    assert len(model.requests) == 3


async def test_an_agent_that_ends_without_an_answer_is_asked_for_one(posting):
    model = _scripted(
        AIMessage("It looks like a good fit."),
        _answer("5+ years of Python in production"),
    )

    result = await build_graph(Container().job_analyst.agent(model=model)).ainvoke(
        INPUT
    )

    assert result["analysis"].fit == 67
    feedback = [m.text for m in model.requests[-1] if isinstance(m, HumanMessage)]
    assert "no_answer" in feedback[-1]


async def test_the_graph_gets_the_same_analysis_from_native_output_and_an_answer_tool(
    posting,
):
    answer = _answer("5+ years of Python in production")
    by_tool = _scripted(answer)
    native = _scripted(answer).model_copy(update={"model_name": "gpt-6-luna"})

    from_tool = await build_graph(Container().job_analyst.agent(model=by_tool)).ainvoke(
        INPUT
    )
    from_native = await build_graph(
        Container().job_analyst.agent(model=native)
    ).ainvoke(INPUT)

    assert "JobRequirements" in by_tool.offered_tools[-1]
    assert "JobRequirements" not in native.offered_tools[-1]
    assert from_tool["analysis"] == from_native["analysis"]
    assert from_native["analysis"].fit == 67
