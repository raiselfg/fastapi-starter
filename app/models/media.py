from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Media(Base):
    __tablename__ = "media"
    __table_args__ = (
        UniqueConstraint("bucket", "key", name="uq_media_bucket_key"),
        CheckConstraint("size_bytes > 0", name="ck_media_size_bytes_positive"),
        CheckConstraint(
            "(width IS NULL AND height IS NULL) "
            "OR (width IS NOT NULL AND height IS NOT NULL AND width > 0 AND height > 0)",
            name="ck_media_dimensions_positive",
        ),
        Index("ix_media_created_at", desc("created_at"), desc("id")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    bucket: Mapped[str] = mapped_column(String(63))
    key: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(127))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
