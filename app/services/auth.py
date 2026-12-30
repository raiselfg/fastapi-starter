from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import (
    has_session_token_format,
    hash_password,
    new_token,
    token_hash,
    verify_password,
)
from app.db.redis import RedisClient
from app.models.session import Session
from app.models.user import User
from app.repository.session import SessionRepository
from app.repository.user import UserRepository
from app.schemas.user import UserRead

SESSION_CACHE_TTL_SECONDS = 15 * 60


class LoginAlreadyExistsError(Exception):
    pass


class InvalidCredentialsError(Exception):
    pass


class InvalidCurrentPasswordError(Exception):
    pass


class AuthenticationRequiredError(Exception):
    pass


class RegistrationDisabledError(Exception):
    pass


@dataclass(frozen=True)
class CurrentSession:
    user: UserRead
    refreshed: bool = False


class CachedSession(BaseModel):
    user: UserRead
    expires_at: datetime


def _token_digest(token: str | None) -> str | None:
    if token is None or not has_session_token_format(token):
        return None
    return token_hash(token)


def _session_cache_key(digest: str) -> str:
    return f"session:{digest}"


class AuthService:
    def __init__(self, db: AsyncSession, redis: RedisClient, settings: Settings):
        self.db = db
        self.redis = redis
        self.users = UserRepository(db)
        self.sessions = SessionRepository(db)
        self.settings = settings

    async def register(self, login: str, password: str) -> User:
        if self.settings.is_registration_disabled:
            raise RegistrationDisabledError("Registration is disabled")

        if await self.users.by_login(login) is not None:
            raise LoginAlreadyExistsError("Login already taken")

        now = datetime.now(UTC)
        user = User(
            id=uuid4(),
            login=login,
            password=await hash_password(password),
            created_at=now,
            updated_at=now,
        )

        try:
            self.users.add(user)
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            cause = getattr(exc.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) == "uq_users_login":
                raise LoginAlreadyExistsError("Login already taken") from None
            raise

        return user

    async def login(self, login: str, password: str) -> tuple[User, str]:
        user = await self.users.by_login(login)
        if user is None or not await verify_password(user.password, password):
            raise InvalidCredentialsError("Invalid login or password")

        now = datetime.now(UTC)
        token = new_token()
        session = Session(
            id=uuid4(),
            user_id=user.id,
            token=token_hash(token),
            expires_at=now + timedelta(seconds=self.settings.session_ttl_seconds),
            created_at=now,
        )

        self.sessions.add(session)
        await self.db.commit()
        await self._cache_session(
            session.token,
            UserRead.model_validate(user),
            session.expires_at,
            now,
        )

        return user, token

    async def _require_active_user(self, token: str | None, now: datetime) -> tuple[Session, User]:
        digest = _token_digest(token)
        if digest is None:
            raise AuthenticationRequiredError("Authentication required")

        pair = await self.sessions.get_active_with_user(digest, now)
        if pair is None:
            raise AuthenticationRequiredError("Authentication required")

        return pair

    def _needs_refresh(self, expires_at: datetime, now: datetime) -> bool:
        return (expires_at - now) < timedelta(seconds=self.settings.session_ttl_seconds / 3)

    async def _cache_session(
        self,
        digest: str,
        user: UserRead,
        expires_at: datetime,
        now: datetime,
    ) -> None:
        ttl = min(SESSION_CACHE_TTL_SECONDS, int((expires_at - now).total_seconds()))
        payload = CachedSession(user=user, expires_at=expires_at).model_dump_json()
        await self.redis.set(_session_cache_key(digest), payload, ttl=ttl)

    async def verify_session(self, token: str | None) -> CurrentSession:
        digest = _token_digest(token)
        if digest is None:
            raise AuthenticationRequiredError("Authentication required")

        now = datetime.now(UTC)

        raw = await self.redis.get(_session_cache_key(digest))
        if raw is not None:
            try:
                cached = CachedSession.model_validate_json(raw)
            except ValidationError:
                cached = None
            if cached is not None and not self._needs_refresh(cached.expires_at, now):
                return CurrentSession(cached.user, refreshed=False)

        pair = await self.sessions.get_active_with_user(digest, now)
        if pair is None:
            raise AuthenticationRequiredError("Authentication required")
        session, user = pair

        if self._needs_refresh(session.expires_at, now):
            refreshed = await self.sessions.refresh(
                session.id, now, now + timedelta(seconds=self.settings.session_ttl_seconds)
            )
            if refreshed is None:
                raise AuthenticationRequiredError("Authentication required")
            await self.db.commit()
            return CurrentSession(UserRead.model_validate(user), refreshed=True)

        session_user = UserRead.model_validate(user)
        await self._cache_session(digest, session_user, session.expires_at, now)
        return CurrentSession(session_user, refreshed=False)

    async def logout(self, token: str | None) -> None:
        digest = _token_digest(token)
        if digest is None:
            return

        session_id = await self.sessions.delete_by_token(digest)
        if session_id is not None:
            await self.db.commit()
        await self.redis.delete(_session_cache_key(digest))

    async def logout_all(self, token: str | None) -> None:
        session, _ = await self._require_active_user(token, datetime.now(UTC))
        revoked_digests = await self.sessions.delete_by_user_id(session.user_id)
        await self.db.commit()
        await self.redis.delete(*(_session_cache_key(digest) for digest in revoked_digests))

    async def change_password(
        self,
        token: str | None,
        current_password: str,
        new_password: str,
    ) -> None:
        _, user = await self._require_active_user(token, datetime.now(UTC))

        if not await verify_password(user.password, current_password):
            raise InvalidCurrentPasswordError("Current password is incorrect")

        user.password = await hash_password(new_password)
        revoked_digests = await self.sessions.delete_by_user_id(user.id)
        await self.db.commit()
        await self.redis.delete(*(_session_cache_key(digest) for digest in revoked_digests))
