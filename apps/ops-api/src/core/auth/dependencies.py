from __future__ import annotations

from typing import Annotated

from fastapi import Cookie, Depends, Request

from src.adapters.oauth_providers import OAuthProvider
from src.app.actor import set_actor, user_actor
from src.core.auth.enums import Role
from src.core.auth.models import User
from src.core.auth.service import AuthService, CurrentSession
from src.core.config import get_settings
from src.core.exceptions import Forbidden, Unauthorized
from src.db.session import SessionDep

SESSION_COOKIE = "ops_session"


def get_auth_service(session: SessionDep) -> AuthService:
    """The auth service on the request's database session"""
    return AuthService(session, get_settings().auth)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_oauth_providers(request: Request) -> dict[str, OAuthProvider]:
    """The OAuth clients the app built at startup, by provider"""
    return request.app.state.oauth_providers


OAuthProvidersDep = Annotated[dict[str, OAuthProvider], Depends(get_oauth_providers)]


async def current_session(
    service: AuthServiceDep,
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> CurrentSession:
    """The signed-in, enabled caller's session, whose user stamps the request's
    writes; the dev user in auth.dev_timezone while auth is disabled"""
    if not service.settings.enabled:
        session = CurrentSession(
            user=await service.dev_user(), timezone=service.settings.dev_timezone
        )
    else:
        session = await service.resolve_session(token) if token else None
        if session is None:
            raise Unauthorized("Sign in to continue")
    set_actor(user_actor(session.user.id))
    return session


async def current_user(
    session: Annotated[CurrentSession, Depends(current_session)],
) -> User:
    """The signed-in, enabled caller"""
    return session.user


CurrentUserDep = Annotated[User, Depends(current_user)]


async def admin_user(user: CurrentUserDep) -> User:
    """The signed-in caller, who must be an admin"""
    if user.role is not Role.ADMIN:
        raise Forbidden("Only the admin can use the portfolio")
    return user


AdminDep = Annotated[User, Depends(admin_user)]

__all__ = [
    "SESSION_COOKIE",
    "AdminDep",
    "AuthServiceDep",
    "CurrentUserDep",
    "OAuthProvidersDep",
    "admin_user",
    "current_session",
    "current_user",
    "get_auth_service",
    "get_oauth_providers",
]
