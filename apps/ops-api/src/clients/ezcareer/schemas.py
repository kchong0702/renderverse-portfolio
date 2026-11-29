from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal
from uuid import UUID

from document_schema import DocumentKind
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from src.clients.ezcareer.types import ModelFamily


class FamilyModels(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    family: ModelFamily
    """The provider"""

    models: list[str]
    """Model names ezcareer-harness offers for it"""


class ModelCatalog(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    families: list[FamilyModels]
    """Every provider ezcareer-harness offers, with its models"""


class ModelChoice(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    family: ModelFamily
    """The model's provider"""

    model: str = Field(min_length=1, max_length=100)
    """A model ezcareer-harness offers for that provider"""


class RunMetadata(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    model: ModelChoice | None = Field(default=None, exclude_if=lambda v: v is None)
    """The model the user picked; None leaves it to ezcareer-harness"""


class MessageMetadata(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    created_at: datetime
    """When the user wrote the message, in UTC"""

    timezone: str
    """The IANA time zone the user wrote it from"""


class Widget(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    label: str | None = None
    """Text the widget shows; shown only when set"""

    input_value: str | None = None
    """A value shown in a disabled input field; shown only when set"""

    input_placeholder: str | None = None
    """Placeholder of an input field the user types in; shown only when set"""

    submit_btn: str | None = None
    """Text of the submit button; shown only when set"""

    cancel_btn: str | None = None
    """Text of the cancel button; shown only when set"""

    choose: Literal["document"] | None = None
    """What the user picks instead of typing; the app lists their documents"""

    kind: DocumentKind | None = None
    """The kind of document to list for choose; every kind when None"""


class Answer(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    input: str | None = None
    """What the user typed in the widget's input field, if anything"""

    accept: bool | None = None
    """True for submit, False for cancel, None when neither was pressed"""


class Decision(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["approve", "reject"]
    """Whether the user lets the tool call run"""

    message: str | None = Field(default=None, exclude_if=lambda v: v is None)
    """Why the user rejected it, which the model gets; None says nothing"""


class Decisions(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    decisions: list[Decision]
    """One decision per tool call the paused task asked about, in its order"""


class Completed(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["completed"] = "completed"
    """The run finished"""

    reply: str
    """The agent's final response"""


class InputRequired(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["input_required"] = "input_required"
    """The run paused to ask the user something"""

    task_id: str
    """The paused task; the answer goes back on it"""

    widget: Widget
    """What to ask the user"""


class Action(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str
    """The tool the model called, such as update_profile"""

    args: dict[str, JsonValue]
    """The arguments the model gave it, not yet checked"""


class ApprovalRequired(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["approval_required"] = "approval_required"
    """The run paused before tool calls the user must approve"""

    task_id: str
    """The paused task; the decisions go back on it"""

    actions: list[Action]
    """The tool calls waiting, in the order the decisions answer them"""


class NextScreen(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    label: str
    """The button's text, such as Add a fact in Portfolio"""

    screen: Literal["portfolio", "documents", "jobs", "settings"]
    """The screen the button opens"""


class Failed(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["failed"] = "failed"
    """The run stopped without a reply"""

    reason: str
    """Why, as ezcareer-harness put it"""

    next: NextScreen | None = None
    """Where the user adds what the run lacked; None when nothing would help"""


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    execute_tool: str
    """The tool a paused run asks ops-api to execute, such as documents; the rest
    are its arguments"""


type ExecuteTool = Callable[[str, str, ToolRequest], Awaitable[BaseModel]]
"""Executes the tool a run's task paused on, given the task and interrupt ids, and
returns the tool result the run resumes with"""


class ToolsRequested(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["tools_requested"] = "tools_requested"
    """The task paused for ops-api to execute tools; never sent to the browser"""

    task_id: str
    """The paused task"""

    requests: list[tuple[str, ToolRequest]]
    """Each tool to execute, under the interrupt id its result goes back under"""


class TaskStarted(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["started"] = "started"
    """The run started"""

    task_id: str
    """The run's task, which Stop cancels"""


class Thinking(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["thinking"] = "thinking"
    """The model reasoned"""

    turn: str
    """The model turn the reasoning belongs to"""

    text: str
    """The next piece of the reasoning's summary"""


class Text(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["text"] = "text"
    """The model wrote"""

    turn: str
    """The model turn the text belongs to"""

    text: str
    """The next piece of the text"""


class Step(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: str
    """The tool call or graph task the step is"""

    parent: str | None
    """The tool call whose workflow runs this step, if any"""

    name: str
    """The tool or graph node, such as analyse_job or fetch"""

    status: Literal["running", "done", "failed", "waiting"]
    """Where the step is"""

    detail: str | None = None
    """Its result or target in plain words, such as 1 cover letter; None when unset"""

    document_id: str | None = None
    """The document the step works on: its tool call's, or once done, the one its
    tool reports, such as a job's copy; None when there is none"""


class StepUpdate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["step"] = "step"
    """A step started, finished, failed or paused"""

    step: Step
    """The step as it stands"""


class Published(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["published"] = "published"
    """The run published an artifact other than its reply, its thinking or its
    text"""

    name: str
    """The artifact's name, such as changeset"""

    data: JsonValue
    """The artifact's one data part"""


class Cancelled(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["cancelled"] = "cancelled"
    """The user stopped the run"""


class Replied(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["replied"] = "replied"
    """The message ending the turn, sent right before how it ended; never sent to
    the browser"""

    message_id: str
    """The harness's id for the message, the same after any reconnect"""


class Reconnecting(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["reconnecting"] = "reconnecting"
    """ops-api lost the harness mid-run and is reaching it again"""

    attempt: int
    """Which try this is, from 1"""

    retry_at: datetime
    """When the try is made"""


class Reconnected(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["reconnected"] = "reconnected"
    """ops-api reached the harness again and follows the run on"""


class ThreadSummary(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    summary: str | None
    """What the agent remembers of the thread's earlier messages; None until it
    summarised any"""


class SummaryUpdate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    summary: str = Field(max_length=20000)
    """The summary the user edited"""


class Usage(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    provider: str
    """The model's family, such as claude"""

    model: str
    """The model the call asked for"""

    agent: str
    """The harness agent whose model made the call"""

    node: str
    """The graph node that made the call"""

    input_tokens: int
    """Input tokens, cache reads and writes included"""

    output_tokens: int
    """Output tokens, reasoning included"""

    cache_read_tokens: int
    """Input tokens read from the prompt cache"""

    cache_write_tokens: int
    """Input tokens written to the prompt cache"""

    reasoning_tokens: int
    """Output tokens spent reasoning"""

    latency_ms: int
    """How long the call took"""

    stop_reason: str | None
    """Why the provider stopped"""

    request_id: str | None
    """The provider's id for the response"""


type RecordUsage = Callable[[UUID, str, str, Usage], Awaitable[None]]
"""Keeps a user's model call, given the thread and A2A task it ran in"""


type RunEvent = (
    TaskStarted
    | Thinking
    | Text
    | StepUpdate
    | Published
    | Completed
    | InputRequired
    | ApprovalRequired
    | Replied
    | Reconnecting
    | Reconnected
    | Failed
    | Cancelled
)
"""One event of a streamed run: its start, its progress, then how it ended"""


__all__ = [
    "Action",
    "Answer",
    "ApprovalRequired",
    "Cancelled",
    "Completed",
    "Decision",
    "Decisions",
    "ExecuteTool",
    "Failed",
    "FamilyModels",
    "InputRequired",
    "MessageMetadata",
    "ModelCatalog",
    "ModelChoice",
    "NextScreen",
    "Published",
    "Reconnected",
    "Reconnecting",
    "RecordUsage",
    "Replied",
    "RunEvent",
    "RunMetadata",
    "Step",
    "StepUpdate",
    "SummaryUpdate",
    "TaskStarted",
    "Text",
    "Thinking",
    "ThreadSummary",
    "ToolRequest",
    "ToolsRequested",
    "Usage",
    "Widget",
]
