from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.session import Session
from app.models.user import User


class SessionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    def add(self, session: Session) -> None:
        self.db.add(session)

    async def get_active_with_user(
        self, digest: str, now: datetime
    ) -> tuple[Session, User] | None:
        stmt = (
            select(Session, User)
            .join(User, Session.user_id == User.id)
            .where(Session.token == digest, Session.expires_at > now)
        )
        result = await self.db.execute(stmt)
        row = result.one_or_none()
        if row is None:
            return None
        session, user = row
        return session, user

    async def refresh(
        self, session_id: UUID, now: datetime, expires_at: datetime
    ) -> datetime | None:
        # Never revive a revoked/expired row or shorten it during concurrent requests.
        stmt = (
            update(Session)
            .where(Session.id == session_id, Session.expires_at > now)
            .values(expires_at=func.greatest(Session.expires_at, expires_at))
            .returning(Session.expires_at)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_by_token(self, digest: str) -> UUID | None:
        stmt = delete(Session).where(Session.token == digest).returning(Session.id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_by_user_id(self, user_id: UUID) -> list[str]:
        stmt = delete(Session).where(Session.user_id == user_id).returning(Session.token)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
