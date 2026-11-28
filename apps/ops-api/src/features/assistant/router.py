from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.sse import EventSourceResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.clients.ezcareer import Answer, SummaryUpdate, ThreadSummary
from src.core.auth.dependencies import current_session, current_user
from src.core.auth.models import User
from src.core.auth.service import CurrentSession
from src.db.session import get_session
from src.features.assistant.enums import Agent
from src.features.assistant.schemas import MessagePage, MessageSend, SessionRead
from src.features.assistant.service import AssistantService, AssistantTurns
from src.features.documents import document_service
from src.features.profile import ProfileService
from src.features.profile.schemas import ProfileDecision
from src.features.settings import settings_service

if TYPE_CHECKING:
    from src.app.container import Container


router = APIRouter(prefix="/assistant", tags=["assistant"])


def assistant_service(
    session: AsyncSession, container: "Container"
) -> AssistantService:
    """The assistant service on the session, its runner from the container"""
    return AssistantService(
        session,
        AssistantTurns(container.session_factory(), container.agent_runner()),
        container.agent_runner(),
        container.run_repository(),
        container.ezcareer(),
        document_service(session, container),
        ProfileService(session),
        settings_service(session, container),
    )


def get_assistant_service(
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
    request: Request,
) -> AssistantService:
    """The assistant service on the request's database session"""
    return assistant_service(session, request.app.state.container)


@router.get("/sessions/{agent}")
async def read_session(
    agent: Agent,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
    document_id: UUID | None = None,
) -> SessionRead:
    """The user's conversation with the agent and its active thread; career-consultant
    keeps one per document_id, which it requires and career-director refuses"""
    return await service.session(user.id, agent, document_id)


@router.post("/sessions/{agent}/threads", status_code=status.HTTP_201_CREATED)
async def clear_conversation(
    agent: Agent,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
    document_id: UUID | None = None,
) -> SessionRead:
    """Clear the conversation, career-consultant's on document_id: new turns go on a
    new thread"""
    return await service.clear(user.id, agent, document_id)


@router.get("/threads/{thread_id}/messages")
async def list_messages(
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
    before: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> MessagePage:
    """A page of the thread's messages before `before`, or its latest, oldest
    first"""
    return await service.messages(user.id, thread_id, before, limit)


@router.post("/threads/{thread_id}/messages")
async def send_message(
    thread_id: UUID,
    message: MessageSend,
    session: Annotated[CurrentSession, Depends(current_session)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> EventSourceResponse:
    """Send the thread's agent a message and stream the turn: it starts, thinks,
    writes and runs steps, then replies, asks back, fails or is stopped"""
    return EventSourceResponse(
        await service.send(session.user.id, thread_id, message.text, session.timezone)
    )


@router.post("/threads/{thread_id}/tasks/{task_id}/answer")
async def answer_task(
    thread_id: UUID,
    task_id: str,
    answer: Answer,
    session: Annotated[CurrentSession, Depends(current_session)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> EventSourceResponse:
    """Answer the widget a paused turn asked, and stream the rest of it"""
    return EventSourceResponse(
        await service.answer(
            session.user.id,
            thread_id,
            task_id,
            answer,
            answer.input or ("Submitted" if answer.accept else "Cancelled"),
            session.timezone,
        )
    )


@router.post("/threads/{thread_id}/tasks/{task_id}/decision")
async def decide_task(
    thread_id: UUID,
    task_id: str,
    decision: ProfileDecision,
    session: Annotated[CurrentSession, Depends(current_session)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> EventSourceResponse:
    """Approve or cancel the profile changes a paused turn proposed, and stream the
    rest of it"""
    return EventSourceResponse(
        await service.decide(
            session.user.id, thread_id, task_id, decision, session.timezone
        )
    )


@router.get("/threads/{thread_id}/stream")
async def resume_turn(
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
    last_event_id: Annotated[str | None, Header()] = None,
) -> EventSourceResponse:
    """Resume the thread's turn after the Last-Event-ID the client last saw; the
    turn kept running while the connection was down"""
    return EventSourceResponse(
        await service.reconnect_stream(user.id, thread_id, last_event_id)
    )


@router.delete(
    "/threads/{thread_id}/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def stop_task(
    thread_id: UUID,
    task_id: str,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> None:
    """Stop the thread's running turn; the user's Stop button"""
    await service.cancel(user.id, thread_id, task_id)


@router.get("/threads/{thread_id}/summary")
async def read_summary(
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> ThreadSummary:
    """What the thread's agent remembers of its earlier messages"""
    return await service.summary(user.id, thread_id)


@router.put("/threads/{thread_id}/summary")
async def update_summary(
    thread_id: UUID,
    update: SummaryUpdate,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[AssistantService, Depends(get_assistant_service)],
) -> ThreadSummary:
    """Replace what the agent remembers of the thread with the user's edit"""
    return await service.update_summary(user.id, thread_id, update)


__all__ = ["assistant_service", "router"]
