from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.cookies import set_session_cookie
from app.core.config import Settings
from app.db.redis import RedisClient
from app.db.s3 import S3Client
from app.services.auth import AuthenticationRequiredError, AuthService, CurrentSession
from app.services.media import MediaService


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_app_settings)]


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


DbSessionDep = Annotated[AsyncSession, Depends(get_db)]


def get_redis(request: Request) -> RedisClient:
    return request.app.state.redis


RedisDep = Annotated[RedisClient, Depends(get_redis)]


def get_auth_service(
    session: DbSessionDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> AuthService:
    return AuthService(session, redis, settings)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_s3(request: Request) -> S3Client:
    return request.app.state.s3


S3Dep = Annotated[S3Client, Depends(get_s3)]


def get_media_service(
    session: DbSessionDep,
    s3: S3Dep,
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
        set_session_cookie(response, token, settings)
    return current_session


CurrentSessionDep = Annotated[CurrentSession, Depends(get_current_session)]
