from collections.abc import AsyncIterator
from hmac import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.identity.models import User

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
