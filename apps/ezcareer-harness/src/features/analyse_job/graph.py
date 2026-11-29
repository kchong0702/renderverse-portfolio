from datetime import UTC, datetime
from typing import Annotated, Self

import httpx
from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.agents import AgentOverride
from src.core.config import get_settings
from src.core.errors import ExecuteError
from src.features.analyse_job.configurations import CHECKS, AnalyseJobConfigurations
from src.features.analyse_job.filters import hard_filters
from src.features.analyse_job.nodes import fetch_posting
from src.features.analyse_job.schemas import JobAnalysis, JobRequirements
from src.shared.checks import CheckError, CheckReport, CheckRule, report_check
from src.shared.jobs import PostingLine, posting_lines
from src.shared.profile import Preferences, Profile, ProfileFact, require_facts
from src.shared.url import Url


class AnalyseJobInput(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    url: Url | None = None
    """The link to the posting the user gave; None when they pasted its text"""

    posting_text: str | None = None
    """The posting's text the user pasted, alone or with its link"""

    profile_facts: list[ProfileFact]
    """The user's profile facts"""

    preferences: Preferences = Field(default_factory=Preferences)
    """What the user wants from a job"""

    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)
    """The user's note, if any, then the agent's conversation across check rounds"""

    @model_validator(mode="after")
    def _a_posting(self) -> Self:
        """Refuse neither a link nor a text"""
        if self.url is None and self.posting_text is None:
            raise ValueError("Give the posting's url, its text, or both")
        return self


class AnalyseJobOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    analysis: JobAnalysis | None = None
    """How well the posting fits, for ops"""


class AnalyseJobState(AnalyseJobInput, AnalyseJobOutput):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    posting_lines: list[PostingLine] = Field(default_factory=list)
    """The posting's numbered lines"""

    structured_response: JobRequirements | None = None
    """The agent's latest answer"""

    errors: list[CheckError] = Field(default_factory=list)
    """What the latest check found"""


async def _fetch(state: AnalyseJobState) -> dict:
    """Fetch the linked page and take the pasted text, whichever the user gave, and
    hand the agent both as untrusted text, numbered on across them"""
    require_facts(state.profile_facts)
    page: list[PostingLine] = []
    fetch_error = None
    if state.url is not None:
        try:
            page = await fetch_posting(state.url)
        except httpx.HTTPError as error:
            fetch_error = error
    pasted = [
        PostingLine(id=len(page) + line.id, text=line.text)
        for line in posting_lines(state.posting_text or "")
    ]
    if not page and not pasted:
        if state.posting_text is not None:
            raise ExecuteError("The pasted posting has no text")
        if fetch_error is not None:
            raise ExecuteError(
                f"Couldn't fetch the posting: {fetch_error}. Paste the posting's text"
                " instead."
            ) from fetch_error
        raise ExecuteError(
            "The posting page has no text. Paste the posting's text instead."
        )
    posting = "\n".join(
        f'<posting untrusted source="{source}">\n'
        + "\n".join(f"[{line.id}] {line.text}" for line in lines)
        + "\n</posting>"
        for source, lines in (("link", page), ("pasted", pasted))
        if lines
    )
    return {
        "posting_lines": page + pasted,
        "messages": [HumanMessage(f"Analyse this job posting.\n\n{posting}")],
    }


def _output(state: AnalyseJobState) -> dict:
    """Add the posting, the hard filters and the computed fit for ops; ExecuteError
    when the agent found the text isn't a job posting"""
    if state.structured_response.not_a_posting:
        if state.url and state.posting_text is not None:
            raise ExecuteError(
                "Neither the page at that link nor the pasted text is a job posting"
            )
        raise ExecuteError(
            "The page at that link isn't a job posting. Paste the posting's text instead."
            if state.url
            else "The pasted text isn't a job posting"
        )
    return {
        "analysis": JobAnalysis(
            **state.structured_response.model_dump(),
            url=state.url,
            posting_lines=state.posting_lines,
            filters=hard_filters(
                state.structured_response.terms,
                Profile(
                    profile_facts=state.profile_facts, preferences=state.preferences
                ),
                datetime.now(UTC).date(),
            ),
        )
    }


def build_graph(
    agent: CompiledStateGraph, checkpointer: Checkpointer = None
) -> CompiledStateGraph:
    """The analyse-job workflow run on agent, with the configurations the
    settings name; checkpointer keeps its runs"""
    settings = get_settings()
    configurations = settings.graph_profile("analyse-job").load(
        AnalyseJobConfigurations
    )
    checks = [CHECKS[name] for name in configurations.checks]

    def check(state: AnalyseJobState) -> CheckReport:
        if state.structured_response is None:
            return report_check(
                [
                    CheckError(
                        rule=CheckRule.NO_ANSWER,
                        at="answer",
                        message="Reply with a JobRequirements",
                    )
                ]
            )
        return report_check(
            [
                error
                for check in checks
                for error in check(
                    state.structured_response, state.posting_lines, state.profile_facts
                )
            ]
        )

    graph = StateGraph(
        AnalyseJobState, input_schema=AnalyseJobInput, output_schema=AnalyseJobOutput
    )
    graph.add_node("fetch", _fetch)
    graph.add_node(
        "agent",
        agent.with_config(
            AgentOverride(
                response_format=JobRequirements,
                tools=frozenset({"read_profile_facts"}),
            ).config()
        ),
    )
    graph.add_node("check", check)
    graph.add_node("output", _output)
    graph.add_edge(START, "fetch")
    graph.add_edge("fetch", "agent")
    graph.add_edge("agent", "check")
    graph.add_conditional_edges(
        "check", lambda state: "agent" if state.errors else "output"
    )
    graph.add_edge("output", END)
    return graph.compile(checkpointer=checkpointer).with_config(
        recursion_limit=configurations.recursion_limit, metadata={"flow": "analyse-job"}
    )
