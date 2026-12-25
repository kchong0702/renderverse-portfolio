from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from observability import configure_observability, shutdown_observability
from observability.langchain import instrument_langchain

from src.app.container import Container
from src.app.router import api_router as v1_router
from src.core.config import get_settings

_settings = get_settings()

container = Container()


def health_check():
    """Health check endpoint for load balancers."""
    return {"status": "ok", "version": _settings.app.version}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifecycle manager"""
    container.wire(modules=["src.app.deps"])

    app.state.container = container

    container.chat_service()
    store = container.session_store()
    store.start(on_sweep=container.message_limiter().sweep)

    yield

    await store.aclose()
    await container.intent_classifier().aclose()

    shutdown_observability()

    container.unwire()


def create_app() -> FastAPI:
    """Create FastAPI app, configuring observability for the serving process"""
    configure_observability(
        _settings.observability,
        version=_settings.app.version,
        env=_settings.app.env,
    )
    instrument_langchain(_settings.observability)

    app = FastAPI(
        title=_settings.app.name.upper(),
        version=_settings.app.version,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin) for origin in _settings.app.cors_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=[
            "Content-Type",
            "Last-Event-ID",
            _settings.session.session_header,
        ],
        expose_headers=["Retry-After"],
    )

    app.include_router(router=v1_router, prefix=_settings.app.route_prefix)

    app.add_api_route(
        path="/health", endpoint=health_check, methods=["GET"], include_in_schema=True
    )

    return app
