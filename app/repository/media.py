from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.media import Media


class MediaRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def by_id(self, media_id: UUID) -> Media | None:
        return await self.db.get(Media, media_id)

    async def by_key(self, bucket: str, key: str) -> Media | None:
        stmt = select(Media).where(Media.bucket == bucket, Media.key == key)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_all(self) -> list[Media]:
        stmt = select(Media).order_by(Media.created_at.desc(), Media.id.desc())
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    def add(self, media: Media) -> None:
        self.db.add(media)

    async def delete_by_id(self, media_id: UUID) -> Media | None:
        stmt = delete(Media).where(Media.id == media_id).returning(Media)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()
