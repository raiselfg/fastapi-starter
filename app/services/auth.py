from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import (
    has_session_token_format,
    hash_password,
    needs_rehash,
    new_token,
    token_hash,
    verify_password,
)
from app.models.session import Session
from app.models.user import User
from app.repository.session import SessionRepository
from app.repository.user import UserRepository
from app.schemas.user import UserRead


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
    session_expires_at: datetime
    refreshed: bool = False


class AuthService:
    def __init__(self, db: AsyncSession, settings: Settings):
        self.db = db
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
        verified = await verify_password(user.password if user else None, password)

        if user is None or not verified:
            raise InvalidCredentialsError("Invalid login or password")

        if needs_rehash(user.password):
            user.password = await hash_password(password)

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

        return user, token

    async def _require_active_session(self, token: str | None, now: datetime) -> Session:
        if token is None or not has_session_token_format(token):
            raise AuthenticationRequiredError("Authentication required")

        session = await self.sessions.get_active(token_hash(token), now)
        if session is None:
            raise AuthenticationRequiredError("Authentication required")

        return session

    async def _require_active_user(self, token: str | None, now: datetime) -> tuple[Session, User]:
        if token is None or not has_session_token_format(token):
            raise AuthenticationRequiredError("Authentication required")

        pair = await self.sessions.get_active_with_user(token_hash(token), now)
        if pair is None:
            raise AuthenticationRequiredError("Authentication required")

        return pair

    def _needs_refresh(self, expires_at: datetime, now: datetime) -> bool:
        return (expires_at - now) < timedelta(seconds=self.settings.session_ttl_seconds / 3)

    async def verify_session(self, token: str | None) -> CurrentSession:
        now = datetime.now(UTC)
        session, user = await self._require_active_user(token, now)

        was_refreshed = self._needs_refresh(session.expires_at, now)
        if was_refreshed:
            refreshed = await self.sessions.refresh(
                session.id, now, now + timedelta(seconds=self.settings.session_ttl_seconds)
            )
            if refreshed is None:
                raise AuthenticationRequiredError("Authentication required")
            await self.db.commit()
            expires_at = refreshed.expires_at
        else:
            expires_at = session.expires_at

        user_read = UserRead.model_validate(user)
        return CurrentSession(user_read, expires_at, refreshed=was_refreshed)

    async def logout(self, token: str | None) -> None:
        if token is None or not has_session_token_format(token):
            return

        session_id = await self.sessions.delete_active(token_hash(token), datetime.now(UTC))
        if session_id is not None:
            await self.db.commit()

    async def logout_all(self, token: str | None) -> None:
        session = await self._require_active_session(token, datetime.now(UTC))
        await self.sessions.delete_by_user_id(session.user_id)
        await self.db.commit()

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
        await self.sessions.delete_by_user_id(user.id)
        await self.db.commit()
