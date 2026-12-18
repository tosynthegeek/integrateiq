from collections.abc import AsyncIterator, Callable, Coroutine
from hmac import compare_digest
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.identity.entra import KeysUnavailable, Verifier
from integrateiq.modules.identity.models import User
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.identity.service import (
    OrganizationUnavailable,
    PermissionDenied,
    require_organization_permission,
)

LOCAL_ISSUER = "integrateiq:local"
_bearer = HTTPBearer(auto_error=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]


async def current_user(
    request: Request,
    session: Session,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    settings: Settings = request.app.state.settings
    if settings.auth_backend == "entra" and credentials:
        verifier: Verifier = request.app.state.entra
        try:
            subject_id = await verifier.subject(credentials.credentials)
        except KeysUnavailable:
            raise HTTPException(503, "Identity provider unavailable") from None
        if subject_id:
            user = await session.scalar(
                select(User).where(
                    User.issuer == verifier.config.issuer, User.subject == subject_id
                )
            )
            if user:
                return user
    if settings.auth_backend == "local_dev" and credentials:
        supplied = credentials.credentials.encode()
        for subject, token in settings.local_auth_tokens.items():
            if compare_digest(supplied, token.get_secret_value().encode()):
                user = await session.scalar(
                    select(User).where(
                        User.issuer == LOCAL_ISSUER, User.subject == subject
                    )
                )
                if user is not None:
                    return user
                break
    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


CurrentUser = Annotated[User, Depends(current_user)]


def tenant_access(
    permission: Permission, *, write: bool = False
) -> Callable[..., Coroutine[Any, Any, UUID]]:
    async def authorize(
        user: CurrentUser,
        session: Session,
        x_organization_id: Annotated[UUID, Header()],
    ) -> UUID:
        try:
            await require_organization_permission(
                session,
                user.id,
                x_organization_id,
                permission,
                lock="share" if write else None,
            )
        except OrganizationUnavailable:
            raise HTTPException(404, "Organization not found") from None
        except PermissionDenied:
            raise HTTPException(403, "Permission denied") from None
        return x_organization_id

    return authorize
