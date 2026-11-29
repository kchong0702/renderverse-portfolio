import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.adapters.event_streams import PostgresRunEventStream
from src.clients.ezcareer import (
    Answer,
    ApprovalRequired,
    Completed,
    Decision,
    Decisions,
    EzcareerClient,
    Failed,
    HarnessUnreachable,
    InputRequired,
    Message,
    MessageMetadata,
    ModelChoice,
    RunEvent,
    RunMetadata,
    TaskStarted,
    TaskStatus,
    ToolRequest,
    ToolsRequested,
    Widget,
    hitl_message,
    new_message,
)
from src.clients.ezcareer.schemas import Text
from src.core.config import EzcareerSettings
from src.core.exceptions import Conflict, NotFound
from src.core.runners import (
    AgentRun,
    AgentRunCoordinator,
    AgentRunner,
    AgentRunStatus,
    AgentToolResult,
    ReadTool,
    RunRepository,
    ToolError,
    ToolExecutor,
)
from src.db.base import utcnow
from tests.conftest import sqlite_event_stream

SETTINGS = EzcareerSettings(
    replay_ttl_seconds=60,
    reconnect_seconds=0.2,
    reconnect_initial_wait_seconds=0.01,
    reconnect_max_wait_seconds=0.02,
    heartbeat_seconds=0.01,
    sweep_seconds=0.01,
)


class _Input(BaseModel):
    pass


class _Shelf(BaseModel):
    books: list[str]


type _Step = RunEvent | ToolsRequested | Exception


class _Harness:
    def __init__(self):
        """Scripts each subscribe's events and each status, recording what it is sent"""
        self.subscribed: list[list[_Step]] = []
        self.statuses: list[TaskStatus | None | Exception] = []
        self.sent: list[tuple[str, Any]] = []
        self.cancelled: list[str] = []

    async def submit(
        self, agent: str, message: Message, metadata: RunMetadata | None
    ) -> str:
        if message.task_id is None:
            self.sent.append(("start", (message, metadata)))
            return "task-1"
        if message.parts[0].metadata:
            self.sent.append(("results", message))
        else:
            self.sent.append(("answer", message))
        return message.task_id

    async def subscribe(
        self, *args: object
    ) -> AsyncIterator[RunEvent | ToolsRequested]:
        for step in self.subscribed.pop(0):
            if isinstance(step, Exception):
                raise step
            yield step

    async def status(
        self,
        executable: str,
        task_id: str | None,
        context_id: str,
        since: datetime | None,
    ) -> TaskStatus | None:
        self.sent.append(("status", {"task_id": task_id, "since": since}))
        status = self.statuses.pop(0)
        if isinstance(status, Exception):
            raise status
        return status

    async def cancel(self, executable: str, task_id: str, context_id: str) -> None:
        self.cancelled.append(task_id)


async def _shelf(user_id: object, request: BaseModel) -> _Shelf:
    return _Shelf(books=["Dune"])


def _as_is(
    sessions: async_sessionmaker[AsyncSession],
    runner: AgentRunner,
    run: AgentRun,
    events: AsyncIterator[RunEvent],
) -> AsyncIterator[BaseModel]:
    return events


def _runner(
    harness: _Harness,
    factory: async_sessionmaker[AsyncSession],
    shelf: Callable[[Any, Any], Any] = _shelf,
    dispatch: Callable[
        [
            async_sessionmaker[AsyncSession],
            AgentRunner,
            AgentRun,
            AsyncIterator[RunEvent],
        ],
        AsyncIterator[BaseModel],
    ] = _as_is,
) -> tuple[AgentRunner, AgentRunCoordinator]:
    """A runner over the scripted harness with one shelf tool, and its coordinator"""
    event_stream = sqlite_event_stream(factory, SETTINGS)
    runner = AgentRunner(
        cast(EzcareerClient, harness),
        ToolExecutor([ReadTool("shelf", _Input, shelf)], factory),
        factory,
        event_stream,
        SETTINGS,
        dispatch,
    )
    return runner, AgentRunCoordinator(factory, event_stream, runner, SETTINGS)


def _supervise(
    runner: AgentRunner,
    coordinator: AgentRunCoordinator,
    agent_run: AgentRun,
    message: Message | None,
) -> AsyncIterator[str]:
    """Run the agent run in a task the coordinator supervises and stream it"""
    coordinator.supervise(
        agent_run, asyncio.create_task(runner.run(agent_run, message))
    )
    return runner.stream(agent_run.id)


async def _start(
    runner: AgentRunner,
    coordinator: AgentRunCoordinator,
    thread_id: str = "chat-1",
    run_metadata: RunMetadata | None = None,
) -> AsyncIterator[str]:
    agent_run = await coordinator.register_run(
        uuid4(), thread_id, "agent", run_metadata
    )
    message = new_message(
        thread_id,
        "m-1",
        "Hi",
        _Input(),
        MessageMetadata(created_at=utcnow(), timezone="UTC"),
    )
    return _supervise(runner, coordinator, agent_run, message)


async def _ended(
    factory: async_sessionmaker[AsyncSession], thread_id: str = "chat-1"
) -> tuple[AgentRunStatus, str | None]:
    """How the thread's run ended and the task it ran"""
    async with factory() as session:
        row = (
            await session.execute(
                select(AgentRun.status, AgentRun.task_id).where(
                    AgentRun.thread_id == thread_id
                )
            )
        ).one()
    return row.status, row.task_id


async def _statuses(stream: AsyncIterator[str]) -> list[str]:
    return [
        e.partition("\n")[0].split('"status":"')[1].split('"')[0] async for e in stream
    ]


def _id(event: str) -> str:
    return next(line[4:] for line in event.splitlines() if line.startswith("id: "))


async def test_a_run_streams_each_event_with_its_id_and_a_retry_hint_first(factory):
    harness = _Harness()
    harness.subscribed = [[Text(turn="t", text="1"), Completed(reply="1")]]
    model = RunMetadata(model=ModelChoice(family="claude", model="claude-sonnet-5-5"))

    events = [
        e
        async for e in await _start(
            *_runner(harness, factory),
            run_metadata=model,
        )
    ]

    run_id = _id(events[0]).partition(":")[0]
    assert events == [
        f'data: {{"status":"started","task_id":"task-1"}}\nid: {run_id}:1\nretry: 2000\n\n',
        f'data: {{"status":"text","turn":"t","text":"1"}}\nid: {run_id}:2\n\n',
        f'data: {{"status":"completed","reply":"1"}}\nid: {run_id}:3\n\n',
    ]
    [(kind, (message, metadata))] = harness.sent
    assert (kind, message.message_id, message.context_id, metadata) == (
        "start",
        "m-1",
        "chat-1",
        model,
    )
    assert message.metadata is not None and message.metadata.timezone == "UTC"


async def test_a_run_ends_as_its_last_event_says_with_the_task_it_followed(factory):
    class _Card(BaseModel):
        status: str = "card"

    async def carded(
        sessions: object,
        runner: AgentRunner,
        run: AgentRun,
        events: AsyncIterator[RunEvent],
    ) -> AsyncIterator[BaseModel]:
        async for event in events:
            yield _Card() if isinstance(event, Completed) else event

    harness = _Harness()
    harness.subscribed = [
        [InputRequired(task_id="task-1", widget=Widget(label="Go?"))],
        [Completed(reply="Done.")],
        [Failed(reason="No.")],
        [Completed(reply="Done.")],
    ]
    ended = []

    for runner in [_runner(harness, factory)] * 3 + [
        _runner(harness, factory, dispatch=carded)
    ]:
        [e async for e in await _start(*runner)]
        ended.append(await _ended(factory))

    assert ended == [
        (AgentRunStatus.INPUT_REQUIRED, "task-1"),
        (AgentRunStatus.COMPLETED, "task-1"),
        (AgentRunStatus.FAILED, "task-1"),
        (AgentRunStatus.INPUT_REQUIRED, "task-1"),
    ]


async def test_a_thread_runs_one_turn_at_a_time(factory):
    release = asyncio.Event()

    class _Waits(_Harness):
        async def subscribe(self, *args: object) -> AsyncIterator[RunEvent]:
            await release.wait()
            yield Completed(reply="1")

    runner = _runner(_Waits(), factory)
    stream = await _start(*runner)

    with pytest.raises(Conflict):
        await _start(*runner)
    release.set()
    [e async for e in stream]


async def test_reconnecting_skips_what_the_client_saw_and_refuses_another_runs_id(
    factory,
):
    harness = _Harness()
    harness.subscribed = [[Text(turn="t", text="1"), Completed(reply="1")]]
    runner, coordinator = _runner(harness, factory)
    events = [e async for e in await _start(runner, coordinator)]

    resumed = [e async for e in await runner.reconnect_stream("chat-1", _id(events[1]))]

    assert resumed == [events[2]]
    with pytest.raises(NotFound):
        await runner.reconnect_stream("chat-1", "0123456789abcdef:1")
    with pytest.raises(NotFound):
        await runner.reconnect_stream("chat-1", "not-an-id")
    with pytest.raises(NotFound):
        await runner.reconnect_stream("chat-2", None)


async def test_the_last_event_kept_while_a_read_waited_in_vain_is_still_sent(
    factory, monkeypatch
):
    runner, coordinator = _runner(_Harness(), factory)
    agent_run = await coordinator.register_run(uuid4(), "chat-1", "agent", None)
    read = PostgresRunEventStream.read

    async def ends_unheard(
        stream: PostgresRunEventStream, run_id: str, after: int, wait: float
    ) -> list[tuple[int, dict[str, Any]]]:
        """Keep the run's last event and save its end as the read times out"""
        monkeypatch.setattr(PostgresRunEventStream, "read", read)
        await stream.append(run_id, Completed(reply="Done.").model_dump(mode="json"))
        async with factory() as session, session.begin():
            await RunRepository(session).update_status(
                run_id, coordinator.owner, AgentRunStatus.COMPLETED, None
            )
        return []

    monkeypatch.setattr(PostgresRunEventStream, "read", ends_unheard)

    assert await _statuses(runner.stream(agent_run.id)) == ["completed"]


async def test_the_tools_a_task_asks_for_are_executed_and_their_results_sent(
    factory,
):
    harness = _Harness()
    harness.subscribed = [
        [
            ToolsRequested(
                task_id="task-1", requests=[("i-1", ToolRequest(execute_tool="shelf"))]
            )
        ],
        [Completed(reply="Dune.")],
    ]

    statuses = await _statuses(await _start(*_runner(harness, factory)))

    assert statuses == ["started", "completed"]
    [_, (kind, results)] = harness.sent
    assert kind == "results"
    assert [(part.metadata, part.data) for part in results.parts] == [
        ({"interrupt_id": "i-1"}, _Shelf(books=["Dune"]))
    ]


async def test_a_tool_that_raises_is_logged_and_answered_with_an_error_so_the_turn_ends(
    factory,
):
    async def broken(user_id: object, request: BaseModel) -> _Shelf:
        raise RuntimeError("The shelf table is gone")

    harness = _Harness()
    harness.subscribed = [
        [
            ToolsRequested(
                task_id="task-1", requests=[("i-1", ToolRequest(execute_tool="shelf"))]
            )
        ],
        [Completed(reply="I couldn't read your shelf.")],
    ]
    runner = _runner(harness, factory, broken)

    with capture_logs() as logs:
        statuses = await _statuses(await _start(*runner))

    assert statuses == ["started", "completed"]
    assert [
        [part.data for part in message.parts]
        for kind, message in harness.sent
        if kind == "results"
    ] == [[ToolError(error="Ops failed to execute shelf")]]
    assert await _ended(factory) == (AgentRunStatus.COMPLETED, "task-1")
    [failed] = [log for log in logs if log["event"] == "tool_failed"]
    assert (failed["tool"], failed["task_id"], failed["exc_info"]) == (
        "shelf",
        "task-1",
        True,
    )


async def test_a_dropped_stream_reconnects_and_follows_the_task_on(factory):
    harness = _Harness()
    harness.subscribed = [
        [Text(turn="t", text="Two "), HarnessUnreachable("stream broke")],
        [Completed(reply="Two fit.")],
    ]
    harness.statuses = [
        HarnessUnreachable("down"),
        TaskStatus(task_id="task-1", status_events=[]),
    ]

    events = [e async for e in await _start(*_runner(harness, factory))]

    statuses = [e.split('"status":"')[1].split('"')[0] for e in events]
    assert statuses == [
        "started",
        "text",
        "reconnecting",
        "reconnecting",
        "reconnected",
        "completed",
    ]
    assert '"attempt":1' in events[2] and '"attempt":2' in events[3]
    assert '"retry_at":"' in events[2]
    assert [
        message["task_id"] for kind, message in harness.sent if kind == "status"
    ] == [
        "task-1",
        "task-1",
    ]


async def test_a_task_that_ended_while_ops_api_was_away_ends_the_run_as_it_did(
    factory,
):
    harness = _Harness()
    harness.subscribed = [[HarnessUnreachable("stream broke")]]
    harness.statuses = [
        TaskStatus(task_id="task-1", status_events=[Completed(reply="Done.")])
    ]

    statuses = await _statuses(await _start(*_runner(harness, factory)))

    assert statuses == ["started", "reconnecting", "reconnected", "completed"]
    assert await _ended(factory) == (AgentRunStatus.COMPLETED, "task-1")


async def test_a_pause_found_on_reconnecting_has_its_tools_executed(factory):
    harness = _Harness()
    harness.subscribed = [
        [HarnessUnreachable("stream broke")],
        [Completed(reply="Dune.")],
    ]
    harness.statuses = [
        TaskStatus(
            task_id="task-1",
            status_events=[
                ToolsRequested(
                    task_id="task-1",
                    requests=[("i-1", ToolRequest(execute_tool="shelf"))],
                )
            ],
        )
    ]

    statuses = await _statuses(await _start(*_runner(harness, factory)))

    assert statuses == ["started", "reconnecting", "reconnected", "completed"]
    assert [kind for kind, _ in harness.sent] == ["start", "status", "results"]


async def test_a_message_the_harness_may_not_have_got_is_found_by_its_thread(
    factory,
):
    class _Lost(_Harness):
        async def submit(self, *args: object) -> str:
            raise HarnessUnreachable("down")

    harness = _Lost()
    harness.statuses = [TaskStatus(task_id="task-7", status_events=[]), None]
    harness.subscribed = [[Completed(reply="Hi.")]]
    before = utcnow()

    statuses = await _statuses(await _start(*_runner(harness, factory)))

    assert statuses == ["reconnecting", "reconnected", "started", "completed"]
    [(kind, asked)] = harness.sent
    assert (kind, asked["task_id"]) == ("status", None)
    assert asked["since"] >= before


async def test_a_pause_found_for_a_message_the_harness_may_not_have_got_is_answerable(
    factory,
):
    class _Lost(_Harness):
        async def submit(self, *args: object) -> str:
            raise HarnessUnreachable("down")

    asked = InputRequired(task_id="task-7", widget=Widget(label="Which role?"))
    harness = _Lost()
    harness.statuses = [TaskStatus(task_id="task-7", status_events=[asked])]
    runner, coordinator = _runner(harness, factory)

    statuses = await _statuses(await _start(runner, coordinator))

    assert statuses == ["reconnecting", "reconnected", "started", "input_required"]
    assert await _ended(factory) == (AgentRunStatus.INPUT_REQUIRED, "task-7")
    assert await runner.paused_task("chat-1") == ("task-7", "input_required")


async def test_a_refused_answer_ends_the_run_with_its_task_and_drops_its_results(
    factory,
):
    class _Refuses(_Harness):
        async def submit(self, *args: object) -> Failed:
            return Failed(reason="No such task")

    runner, coordinator = _runner(_Refuses(), factory)
    agent_run = await coordinator.register_run(
        uuid4(), "chat-1", "agent", None, "task-1"
    )
    async with factory() as session, session.begin():
        session.add(
            AgentToolResult(
                user_id=agent_run.user_id,
                interrupt_id="i-1",
                task_id="task-1",
                tool="shelf",
                result={},
            )
        )

    statuses = await _statuses(
        _supervise(
            runner,
            coordinator,
            agent_run,
            hitl_message("chat-1", "task-1", Answer(input="Yes")),
        )
    )

    assert statuses == ["failed"]
    assert await _ended(factory) == (AgentRunStatus.FAILED, "task-1")
    async with factory() as session:
        assert await session.get(AgentToolResult, "i-1") is None


async def test_an_answer_the_harness_may_not_have_got_announces_its_task_once(
    factory,
):
    class _LostAnswer(_Harness):
        async def submit(self, agent: str, message: Message, *args: object) -> str:
            if message.task_id is None:
                return await super().submit(agent, message, None)
            raise HarnessUnreachable("down")

    harness = _LostAnswer()
    harness.subscribed = [
        [ApprovalRequired(task_id="task-1", actions=[])],
        [Completed(reply="Done.")],
        [Completed(reply="Done.")],
    ]
    harness.statuses = [
        TaskStatus(task_id="task-1", status_events=[]),
        TaskStatus(task_id="task-1", status_events=[]),
    ]

    async def rejected(
        sessions: object,
        runner: AgentRunner,
        run: AgentRun,
        events: AsyncIterator[RunEvent],
    ) -> AsyncIterator[BaseModel]:
        async for event in events:
            if isinstance(event, ApprovalRequired):
                rejection = Decisions(decisions=[Decision(type="reject")])
                async for continued in runner.follow(
                    run, hitl_message(run.thread_id, event.task_id, rejection)
                ):
                    yield continued
            else:
                yield event

    runner, coordinator = _runner(harness, factory, dispatch=rejected)
    started = await _statuses(await _start(runner, coordinator))
    agent_run = await coordinator.register_run(
        uuid4(), "chat-2", "agent", None, "task-1"
    )
    answered = await _statuses(
        _supervise(
            runner,
            coordinator,
            agent_run,
            hitl_message("chat-2", "task-1", Answer(input="Yes")),
        )
    )

    assert started == [
        "started",
        "reconnecting",
        "reconnected",
        "started",
        "completed",
    ]
    assert answered == ["reconnecting", "reconnected", "started", "completed"]


async def test_a_task_the_harness_lost_fails_the_run(factory):
    harness = _Harness()
    harness.subscribed = [[HarnessUnreachable("stream broke")]]
    harness.statuses = [None]

    events = [e async for e in await _start(*_runner(harness, factory))]

    assert events[-1].startswith(
        'data: {"status":"failed","reason":"The assistant lost this reply.'
    )


async def test_a_harness_gone_past_the_reconnect_window_abandons_the_run_and_stops_its_task(
    factory,
):
    harness = _Harness()
    harness.subscribed = [[HarnessUnreachable("stream broke")]]
    harness.statuses = [HarnessUnreachable("down")] * 1000

    events = [e async for e in await _start(*_runner(harness, factory))]

    assert events[-1].startswith(
        'data: {"status":"failed","reason":"The assistant stopped responding.'
        ' Send your message again."'
    )
    assert all('"status":"reconnecting"' in e for e in events[1:-1])
    assert len(events) > 3
    assert harness.cancelled == ["task-1"]
    assert await _ended(factory) == (AgentRunStatus.ABANDONED, "task-1")


async def test_a_run_taken_over_is_followed_by_reaching_the_harness_again(
    factory,
):
    harness = _Harness()
    harness.statuses = [
        TaskStatus(task_id="task-1", status_events=[Completed(reply="Done.")])
    ]
    runner, coordinator = _runner(harness, factory)
    agent_run = await coordinator.register_run(
        uuid4(), "chat-1", "agent", None, "task-1"
    )

    _supervise(runner, coordinator, agent_run, None)

    assert await _statuses(await runner.reconnect_stream("chat-1", None)) == [
        "reconnecting",
        "reconnected",
        "completed",
    ]
    assert [kind for kind, _ in harness.sent] == ["status"]
    assert await _ended(factory) == (AgentRunStatus.COMPLETED, "task-1")


async def test_a_run_taken_over_reaches_the_task_its_events_announced(factory):
    harness = _Harness()
    harness.statuses = [
        TaskStatus(task_id="task-2", status_events=[Completed(reply="Done.")])
    ]
    runner, coordinator = _runner(harness, factory)
    agent_run = await coordinator.register_run(uuid4(), "chat-1", "agent", None)
    await sqlite_event_stream(factory, SETTINGS).append(
        agent_run.id, TaskStarted(task_id="task-2").model_dump(mode="json")
    )

    statuses = await _statuses(_supervise(runner, coordinator, agent_run, None))

    assert statuses == ["started", "reconnecting", "reconnected", "completed"]
    assert [
        message["task_id"] for kind, message in harness.sent if kind == "status"
    ] == ["task-2"]
    assert await _ended(factory) == (AgentRunStatus.COMPLETED, "task-2")
