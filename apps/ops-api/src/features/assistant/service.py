from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

from document_schema import ChangesetStatus
from pydantic import BaseModel, JsonValue, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.ezcareer import (
    Answer,
    ApprovalRequired,
    Cancelled,
    Completed,
    Decision,
    Decisions,
    EzcareerClient,
    Failed,
    InputRequired,
    Message,
    MessageMetadata,
    Published,
    Replied,
    RunEvent,
    Step,
    StepUpdate,
    SummaryUpdate,
    ThreadSummary,
    new_message,
)
from src.core.exceptions import Conflict, InvalidInput, NotFound
from src.core.logging import get_logger
from src.core.runners import AgentRun, AgentRunner, AgentRunStatus, RunRepository
from src.db.base import utcnow
from src.features.assistant.enums import Agent, MessageRole
from src.features.assistant.models import (
    AgentSession,
    AgentThread,
    ThreadMessage,
    ThreadMessageChangeset,
)
from src.features.assistant.repository import AssistantRepository
from src.features.assistant.schemas import (
    ConsultantInput,
    MessagePage,
    SessionRead,
    SkippedTurn,
    StartedTurn,
    ThreadMessageRead,
)
from src.features.documents import (
    ChangesetArtifact,
    ChangesetProposed,
    DocumentService,
)
from src.features.documents.models import Document
from src.features.documents.repository import DocumentRepository
from src.features.profile import ProfileService
from src.features.profile.profile_edits import ProfileEdits
from src.features.profile.schemas import (
    ProfileApproval,
    ProfileDecision,
    ProfileSaved,
    UpdateProfileArgs,
)
from src.features.settings import SettingsService

logger = get_logger(__name__)


class AssistantTurns:
    def __init__(self, factory: async_sessionmaker[AsyncSession], runner: AgentRunner):
        """Stream agent turns rewritten for the browser and keep each turn's answer, on
        sessions of their own since a turn outlives its request"""
        self._factory = factory
        """Sessions for the answers, changesets and profile edits a turn reads"""

        self._runner = runner
        """What runs the turns"""

        self._edits = ProfileEdits(factory)
        """The approval card for the profile changes a turn proposes"""

    async def _review(
        self, user_id: UUID, review: ApprovalRequired
    ) -> ProfileApproval | str:
        """The card for the one update_profile call a turn paused on, or why it can't
        be shown"""
        if [action.name for action in review.actions] != ["update_profile"]:
            return "Propose all changes in one update_profile call"
        try:
            return await self._edits.approval(
                user_id,
                review.task_id,
                UpdateProfileArgs.model_validate(review.actions[0].args),
            )
        except (ValidationError, NotFound, InvalidInput, Conflict) as error:
            return str(error)

    async def _changeset(
        self, user_id: UUID, data: JsonValue
    ) -> ChangesetProposed | None:
        """The changeset a turn published as stored, for the browser; None, logged,
        when it names no changeset of the user's"""
        try:
            artifact = ChangesetArtifact.model_validate(data)
        except ValidationError as error:
            logger.warning("changeset_skipped", reason=str(error))
            return None
        async with self._factory() as session:
            repository = DocumentRepository(session)
            document = await repository.get_owned(
                Document, user_id, artifact.document_id
            )
            row = (
                await repository.get_changeset(document.id, artifact.changeset_id)
                if document
                else None
            )
        if document is None or row is None:
            logger.warning("changeset_skipped", reason="No such changeset")
            return None
        return ChangesetProposed(
            document_id=document.id, changeset_id=row.id, created_at=row.created_at
        )

    async def _keep_answer(
        self,
        run: AgentRun,
        replied: Replied | None,
        ended: BaseModel,
        steps: dict[str, Step],
        changesets: list[UUID],
    ) -> None:
        """Keep how the run ended as the agent's message, once even after a
        reconnect"""
        match ended:
            case Completed(reply=reply):
                text, failure = reply, None
            case InputRequired(widget=widget):
                text, failure = widget.label or "", None
            case Failed(reason=reason):
                text, failure = "", reason
            case Cancelled():
                text, failure = "", "You stopped this reply."
            case _:
                text, failure = "", None
        thread_id = UUID(run.thread_id)
        async with self._factory() as session, session.begin():
            thread = await session.get_one(AgentThread, thread_id)
            message_id = replied.message_id if replied else f"run-{run.id}"
            row = await session.get(ThreadMessage, message_id)
            if row is None and replied:
                row = await session.get(ThreadMessage, f"run-{run.id}")
                if row:
                    row.id = message_id
            if row is None:
                row = ThreadMessage(
                    id=message_id,
                    user_id=run.user_id,
                    thread_id=thread_id,
                    role=MessageRole.AGENT,
                    agent=run.agent,
                    document_id=thread.document_id,
                )
                session.add(row)
            row.text = text
            row.steps = list(steps.values()) or row.steps or []
            kept = {changeset.id for changeset in row.changesets}
            session.add_all(
                ThreadMessageChangeset(
                    user_id=run.user_id, message_id=row.id, changeset_id=changeset_id
                )
                for changeset_id in changesets
                if changeset_id not in kept
            )
            row.failure = failure

    async def _browser_events(
        self,
        run: AgentRun,
        events: AsyncIterator[RunEvent],
        steps: dict[str, Step],
        changesets: list[UUID],
    ) -> AsyncIterator[BaseModel]:
        """A turn's events as the browser gets them, keeping the turn's answer as a
        message when it ends; steps and changesets keep what it ran and proposed"""
        replied = None
        async for event in events:
            match event:
                case Replied():
                    replied = event
                case StepUpdate():
                    steps[event.step.id] = event.step
                    yield event
                case ApprovalRequired():
                    review = await self._review(run.user_id, event)
                    if isinstance(review, ProfileApproval):
                        await self._keep_answer(run, replied, review, steps, changesets)
                        yield review
                        continue
                    async for continued in self._browser_events(
                        run,
                        self._runner.continue_turn(
                            run,
                            event.task_id,
                            Decisions(
                                decisions=[Decision(type="reject", message=review)]
                                * len(event.actions)
                            ),
                        ),
                        steps,
                        changesets,
                    ):
                        yield continued
                case Published(name="profile_updated"):
                    yield ProfileSaved.model_validate(event.data)
                case Published(name="changeset"):
                    proposed = await self._changeset(run.user_id, event.data)
                    if proposed and proposed.changeset_id not in changesets:
                        changesets.append(proposed.changeset_id)
                        yield proposed
                case Published():
                    pass
                case Completed() | InputRequired() | Failed() | Cancelled():
                    await self._keep_answer(run, replied, event, steps, changesets)
                    yield event
                case _:
                    yield event

    async def keep_answer(self, run: AgentRun, events: AsyncIterator[RunEvent]) -> None:
        """Keep the answer of a turn from the events its task ended with"""
        async for _ in self._browser_events(run, events, {}, []):
            pass

    def start_turn(self, run: AgentRun, message: Message) -> AsyncIterator[str]:
        """Stream the turn the user's message starts"""
        return self._runner.stream(
            run,
            self._browser_events(run, self._runner.start_turn(run, message), {}, []),
        )

    def continue_turn(
        self, run: AgentRun, task_id: str, answer: Answer | Decisions
    ) -> AsyncIterator[str]:
        """Stream the rest of the turn paused on task_id once it has the user's answer
        or decisions"""
        return self._runner.stream(
            run,
            self._browser_events(
                run, self._runner.continue_turn(run, task_id, answer), {}, []
            ),
        )

    def take_over_turn(self, run: AgentRun) -> None:
        """Carry on the turn of a run a dead process left, for its readers"""
        self._runner.write_in_background(
            run,
            self._browser_events(run, self._runner.reconnect_turn(run), {}, []),
        )


class AssistantService:
    def __init__(
        self,
        session: AsyncSession,
        turns: AssistantTurns,
        runner: AgentRunner,
        runs: RunRepository,
        ezcareer: EzcareerClient,
        documents: DocumentService,
        profile: ProfileService,
        settings: SettingsService,
    ):
        """Hold the request's session, its repository, the turns, the runner, the runs,
        the harness and the services a turn's input and metadata come from"""
        self._session = session
        self._repository = AssistantRepository(session)
        self._turns = turns
        self._runner = runner
        self._runs = runs
        self._ezcareer = ezcareer
        self._documents = documents
        self._profile = profile
        self._settings = settings

    async def _thread(
        self, user_id: UUID, thread_id: UUID, *, writing: bool = False
    ) -> tuple[Agent, UUID | None]:
        """The agent of the user's thread's session and the thread's document;
        NotFound when it is not theirs, Conflict when writing to it once cleared"""
        found = await self._repository.get_thread(user_id, thread_id)
        if found is None:
            raise NotFound("No such thread")
        agent, document_id, cleared = found
        if writing and cleared:
            raise Conflict("This conversation was cleared and a new one started")
        return agent, document_id

    async def _agent_session(self, user_id: UUID, agent: Agent) -> AgentSession:
        """The user's session with the agent; NotFound before sign-in made it"""
        row = await self._repository.get_session(user_id, agent)
        if row is None:
            raise NotFound("Sign in again to talk to this agent")
        return row

    async def _document_thread(self, user_id: UUID, document_id: UUID) -> AgentThread:
        """The active career-consultant thread on the user's document, made the first
        time; NotFound when the document is not theirs"""
        await self._documents.require(user_id, document_id)
        return await self._repository.get_or_create_active_thread(
            await self._agent_session(user_id, Agent.CAREER_CONSULTANT),
            document_id,
        )

    async def _save_message(
        self,
        run: AgentRun,
        message: ThreadMessage,
        abandoned: tuple[AgentRun, AsyncIterator[RunEvent]] | None = None,
    ) -> None:
        """Keep the abandoned run's answer if any, logging one it could not keep, and
        commit the user's message, failing the new run when that fails"""
        if abandoned:
            try:
                await self._turns.keep_answer(*abandoned)
            except Exception:
                logger.exception("abandoned_answer_lost", run_id=abandoned[0].id)
        try:
            await self._repository.create(message)
            await self._session.commit()
        except BaseException:
            await self._runs.update_status(run.id, AgentRunStatus.FAILED, None)
            raise

    async def session(
        self, user_id: UUID, agent: Agent, document_id: UUID | None
    ) -> SessionRead:
        """The user's conversation with the agent and its active thread, the
        document's for career-consultant"""
        match agent, document_id:
            case Agent.CAREER_DIRECTOR, None:
                thread_id = (
                    await self._repository.get_or_create_active_thread(
                        await self._agent_session(user_id, agent), None
                    )
                ).id
            case Agent.CAREER_CONSULTANT, UUID() as document_id:
                thread_id = (await self._document_thread(user_id, document_id)).id
            case Agent.CAREER_DIRECTOR, _:
                raise InvalidInput(
                    "career-director's conversation is about no document"
                )
            case _:
                raise InvalidInput("Say which document the conversation is about")
        return SessionRead(agent=agent, thread_id=thread_id)

    async def clear(
        self, user_id: UUID, agent: Agent, document_id: UUID | None
    ) -> SessionRead:
        """Clear the conversation the agent's session holds, the document's for
        career-consultant: new turns go on a new thread"""
        current = await self.session(user_id, agent, document_id)
        thread = await self._repository.create_replacement_thread(current.thread_id)
        return SessionRead(agent=agent, thread_id=thread.id)

    async def messages(
        self, user_id: UUID, thread_id: UUID, before: str | None, limit: int
    ) -> MessagePage:
        """Up to limit of the thread's messages before the message `before`, or its
        latest, oldest first"""
        await self._thread(user_id, thread_id)
        seen = await self._repository.get_message(thread_id, before) if before else None
        if before and seen is None:
            raise NotFound("No such message")
        rows = await self._repository.list_messages(thread_id, seen, limit + 1)
        return MessagePage(
            messages=[ThreadMessageRead.model_validate(r) for r in rows[:limit][::-1]],
            has_more=len(rows) > limit,
        )

    async def send(
        self, user_id: UUID, thread_id: UUID, text: str, timezone: str
    ) -> AsyncIterator[str]:
        """Save the user's message and start a turn on it, or answer the pause the last
        turn ended on; Conflict while a turn runs"""
        agent, document_id = await self._thread(user_id, thread_id, writing=True)
        if paused := await self._runs.get_paused_task(str(thread_id)):
            task_id, asked = paused
            return await self.answer(
                user_id,
                thread_id,
                task_id,
                Decisions(decisions=[Decision(type="reject", message=text)])
                if asked == "profile_approval"
                else Answer(input=text, accept=True),
                text,
                timezone,
            )
        profile = await self._profile.agent_profile(user_id)
        match agent, document_id:
            case Agent.CAREER_CONSULTANT, UUID() as document_id:
                data: BaseModel = ConsultantInput(
                    profile_facts=profile.profile_facts,
                    preferences=profile.preferences,
                    desired_document_id=document_id,
                )
            case Agent.CAREER_DIRECTOR, None:
                data = profile
            case _:
                raise NotFound("No such thread")
        created_at = utcnow()
        message = ThreadMessage(
            id=uuid4().hex,
            user_id=user_id,
            thread_id=thread_id,
            role=MessageRole.USER,
            text=text,
            timezone=timezone,
            document_id=document_id,
            created_at=created_at,
        )
        metadata = await self._settings.run_metadata(user_id)
        await self._session.commit()
        run, abandoned = await self._runner.start_run(
            user_id, str(thread_id), agent.value, metadata
        )
        await self._save_message(run, message, abandoned)
        return self._turns.start_turn(
            run,
            new_message(
                str(thread_id),
                message.id,
                text,
                data,
                MessageMetadata(created_at=created_at, timezone=timezone),
            ),
        )

    async def answer(
        self,
        user_id: UUID,
        thread_id: UUID,
        task_id: str,
        answer: Answer | Decisions,
        text: str,
        timezone: str,
    ) -> AsyncIterator[str]:
        """Save the user's answer as text and send it to the turn paused on task_id;
        Conflict while a turn runs"""
        agent, document_id = await self._thread(user_id, thread_id, writing=True)
        metadata = await self._settings.run_metadata(user_id)
        await self._session.commit()
        run = await self._runs.create_run(
            user_id, str(thread_id), agent.value, metadata, task_id
        )
        await self._save_message(
            run,
            ThreadMessage(
                id=uuid4().hex,
                user_id=user_id,
                thread_id=thread_id,
                role=MessageRole.USER,
                text=text,
                timezone=timezone,
                document_id=document_id,
            ),
        )
        return self._turns.continue_turn(run, task_id, answer)

    async def decide(
        self,
        user_id: UUID,
        thread_id: UUID,
        task_id: str,
        decision: ProfileDecision,
        timezone: str,
    ) -> AsyncIterator[str]:
        """Approve or cancel the profile changes a paused turn proposed and return the
        rest of its events as they come"""
        return await self.answer(
            user_id,
            thread_id,
            task_id,
            Decisions(
                decisions=[
                    Decision(type="approve")
                    if decision.approve
                    else Decision(type="reject", message=decision.message)
                ]
            ),
            "Approved" if decision.approve else decision.message or "Declined",
            timezone,
        )

    async def reconnect_stream(
        self, user_id: UUID, thread_id: UUID, last_event_id: str | None
    ) -> AsyncIterator[str]:
        """The thread's current turn after the Last-Event-ID the client last saw;
        NotFound when there is none to resume"""
        await self._thread(user_id, thread_id)
        return await self._runner.reconnect_stream(str(thread_id), last_event_id)

    async def cancel(self, user_id: UUID, thread_id: UUID, task_id: str) -> None:
        """Stop the thread's running turn"""
        agent, _ = await self._thread(user_id, thread_id)
        await self._ezcareer.cancel(agent.value, task_id, str(thread_id))

    async def summary(self, user_id: UUID, thread_id: UUID) -> ThreadSummary:
        """What the thread's agent remembers of its earlier messages"""
        agent, _ = await self._thread(user_id, thread_id)
        return await self._ezcareer.summary(str(thread_id), agent.value)

    async def update_summary(
        self, user_id: UUID, thread_id: UUID, update: SummaryUpdate
    ) -> ThreadSummary:
        """Replace the thread's summary with the user's edit"""
        agent, _ = await self._thread(user_id, thread_id)
        return await self._ezcareer.update_summary(str(thread_id), agent.value, update)

    async def edit(
        self, user_id: UUID, document: Document, text: str, timezone: str
    ) -> StartedTurn | SkippedTurn:
        """Start a turn of the document's career-consultant thread on text, or say why
        not: a changeset waits, or the thread is busy or waits on the user"""
        if any(
            row.changeset.status is ChangesetStatus.PENDING
            for row in await self._documents.changesets(user_id, document.id)
        ):
            return SkippedTurn(
                document_id=document.id, reason="Its proposed edits wait for review"
            )
        thread = await self._document_thread(user_id, document.id)
        if await self._runs.get_paused_task(str(thread.id)):
            return SkippedTurn(
                document_id=document.id,
                reason="Its chat waits for the user to answer a question",
            )
        try:
            await self.send(user_id, thread.id, text, timezone)
        except Conflict:
            return SkippedTurn(
                document_id=document.id,
                reason="Its chat is already working on a reply",
            )
        return StartedTurn(document_id=document.id, title=document.title)


__all__ = ["AssistantService"]
