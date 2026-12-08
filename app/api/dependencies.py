from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.cookies import set_session_cookie
from app.core import config
from app.db.session import get_db
from app.services.auth import AuthenticationRequiredError, AuthService, CurrentSession
from app.services.media import MediaService
from app.services.session_cache import SessionCache


def get_session_cache(request: Request) -> SessionCache | None:
    return getattr(request.app.state, "session_cache", None)


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    session_cache: Annotated[SessionCache | None, Depends(get_session_cache)],
) -> AuthService:
    return AuthService(session, config.get_settings(), session_cache=session_cache)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_s3(request: Request) -> Any:
    return request.app.state.s3


def get_media_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    s3: Annotated[Any, Depends(get_s3)],
) -> MediaService:
    return MediaService(session, s3, config.get_settings())


MediaServiceDep = Annotated[MediaService, Depends(get_media_service)]


def get_session_token(request: Request) -> str | None:
    return request.cookies.get(config.get_settings().cookie_name)


SessionTokenDep = Annotated[str | None, Depends(get_session_token)]


async def get_current_session(
    response: Response, auth: AuthServiceDep, token: SessionTokenDep
) -> CurrentSession:
    try:
        current_session = await auth.verify_session(token)
    except AuthenticationRequiredError:
        raise HTTPException(status_code=401, detail="Authentication required") from None
    if current_session.refreshed and token is not None:
        now = datetime.now(UTC)
        remaining = max(0, int((current_session.session_expires_at - now).total_seconds()))
        set_session_cookie(response, token, max_age=remaining)
    return current_session


CurrentSessionDep = Annotated[CurrentSession, Depends(get_current_session)]
