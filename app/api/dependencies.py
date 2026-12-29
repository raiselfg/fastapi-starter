from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.cookies import set_session_cookie
from app.core.config import Settings
from app.db.session import get_db
from app.services.auth import AuthenticationRequiredError, AuthService, CurrentSession
from app.services.media import MediaService, S3Client


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_app_settings)]


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: SettingsDep,
) -> AuthService:
    return AuthService(session, settings)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_s3(request: Request) -> S3Client:
    return request.app.state.s3


def get_media_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    s3: Annotated[S3Client, Depends(get_s3)],
    settings: SettingsDep,
) -> MediaService:
    return MediaService(session, s3, settings)


MediaServiceDep = Annotated[MediaService, Depends(get_media_service)]


def get_session_token(request: Request, settings: SettingsDep) -> str | None:
    return request.cookies.get(settings.cookie_name)


SessionTokenDep = Annotated[str | None, Depends(get_session_token)]


async def get_current_session(
    response: Response,
    auth: AuthServiceDep,
    token: SessionTokenDep,
    settings: SettingsDep,
) -> CurrentSession:
    try:
        current_session = await auth.verify_session(token)
    except AuthenticationRequiredError:
        raise HTTPException(status_code=401, detail="Authentication required") from None
    if current_session.refreshed and token is not None:
        now = datetime.now(UTC)
        remaining = max(0, int((current_session.session_expires_at - now).total_seconds()))
        set_session_cookie(response, token, settings, max_age=remaining)
    return current_session


CurrentSessionDep = Annotated[CurrentSession, Depends(get_current_session)]
