from itertools import chain

from dependency_injector import containers, providers

from src.adapters.event_streams import create_run_event_stream
from src.adapters.job_sources import build_job_source
from src.adapters.oauth_providers import build_providers
from src.adapters.storage import create_storage
from src.clients.artifact import ArtifactClient
from src.clients.ezcareer import EzcareerClient
from src.clients.google import GoogleClient
from src.core.config import get_settings
from src.core.runners import (
    AgentRunCoordinator,
    AgentRunner,
    ToolExecutor,
    UsageLedger,
    WorkflowRunner,
)
from src.db.session import create_engine, create_session_factory
from src.features.applications import application_tools
from src.features.assistant.service import dispatch_turn_events
from src.features.calendar import calendar_tools
from src.features.documents import document_tools
from src.features.inbox import inbox_tools
from src.features.jobs import job_tools
from src.features.profile import profile_tools


class Container(containers.DeclarativeContainer):
    __self__ = providers.Self()

    settings = providers.Singleton(get_settings)

    artifact = providers.Singleton(ArtifactClient, settings=settings.provided.artifact)

    engine = providers.Singleton(create_engine, settings=settings.provided.database)

    session_factory = providers.Singleton(create_session_factory, engine=engine)

    oauth_providers = providers.Singleton(
        build_providers, settings=settings.provided.auth
    )

    ledger = providers.Singleton(
        UsageLedger,
        session_factory=session_factory,
        settings=settings.provided.ezcareer,
    )

    ezcareer = providers.Singleton(
        EzcareerClient,
        settings=settings.provided.ezcareer,
        record_usage=ledger.provided.record,
    )

    run_event_stream = providers.Singleton(
        create_run_event_stream,
        sessions=session_factory,
        settings=settings.provided.ezcareer,
        database=settings.provided.database,
        valkey=settings.provided.valkey,
    )

    google = providers.Singleton(GoogleClient, settings=settings.provided.google)

    job_source = providers.Singleton(
        build_job_source,
        source=settings.provided.jobs.source,
        jsearch=settings.provided.jsearch,
    )

    storage = providers.Singleton(
        create_storage,
        settings=settings.provided.storage,
        route_prefix=settings.provided.app.route_prefix,
        secret=settings.provided.auth.secret_key,
    )

    tools = providers.Singleton(
        ToolExecutor,
        providers.Callable(
            list,
            providers.Callable(
                chain,
                providers.Callable(
                    inbox_tools,
                    session_factory,
                    google,
                    settings.provided.google,
                ),
                providers.Callable(
                    document_tools,
                    session_factory,
                    storage,
                    settings.provided.documents,
                ),
                providers.Callable(job_tools, session_factory, job_source, __self__),
                providers.Callable(profile_tools, session_factory),
                providers.Callable(application_tools, session_factory),
                providers.Callable(
                    calendar_tools,
                    session_factory,
                    google,
                    settings.provided.google,
                ),
            ),
        ),
        sessions=session_factory,
    )

    workflow_runner = providers.Singleton(
        WorkflowRunner, ezcareer=ezcareer, tools=tools
    )

    agent_runner = providers.Singleton(
        AgentRunner,
        ezcareer=ezcareer,
        tools=tools,
        sessions=session_factory,
        event_stream=run_event_stream,
        settings=settings.provided.ezcareer,
        dispatch=providers.Object(dispatch_turn_events),
    )

    run_coordinator = providers.Singleton(
        AgentRunCoordinator,
        sessions=session_factory,
        event_stream=run_event_stream,
        runner=agent_runner,
        settings=settings.provided.ezcareer,
    )
