import io
from contextlib import suppress
from datetime import UTC, datetime
from typing import BinaryIO, Protocol
from uuid import UUID, uuid4

from PIL import Image, UnidentifiedImageError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.helpers.media import detect_file_type, optimize_image
from app.models.media import Media
from app.repository.media import MediaRepository

IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "image/avif"})
ALLOWED_MIMES = IMAGE_MIMES | {"application/pdf"}
MAX_MEDIA_SIZE_BYTES = 10 * 1024 * 1024
MEDIA_CACHE_CONTROL = "public, max-age=31536000, immutable"
PG_FOREIGN_KEY_VIOLATION = "23503"


class S3Client(Protocol):
    def upload_fileobj(
        self,
        Fileobj: BinaryIO,
        Bucket: str,
        Key: str,
        ExtraArgs: dict[str, str] | None = None,
    ) -> None: ...

    def delete_object(self, Bucket: str, Key: str) -> object: ...


class EmptyMediaError(Exception):
    pass


class MediaTooLargeError(Exception):
    pass


class UnsupportedMediaTypeError(Exception):
    pass


class InvalidImageError(Exception):
    pass


class MediaNotFoundError(Exception):
    pass


class MediaInUseError(Exception):
    pass


def _get_stream_size(source: BinaryIO) -> int:
    source.seek(0, io.SEEK_END)
    size = source.tell()
    source.seek(0)
    return size


class MediaService:
    def __init__(self, db: AsyncSession, s3: S3Client, settings: Settings) -> None:
        self.db = db
        self.media = MediaRepository(db)
        self.s3 = s3
        self.settings = settings

    async def list_media(self) -> list[Media]:
        return await self.media.list_all()

    async def upload_media(self, source: BinaryIO) -> Media:
        bucket = self.settings.s3_bucket
        input_size = await run_in_threadpool(_get_stream_size, source)
        if input_size == 0:
            raise EmptyMediaError("Uploaded file is empty")
        if input_size > MAX_MEDIA_SIZE_BYTES:
            raise MediaTooLargeError("Uploaded file is too large")

        try:
            mime_type, ext = await run_in_threadpool(detect_file_type, source)
        except ValueError as exc:
            raise EmptyMediaError("Uploaded file is empty") from exc

        if mime_type not in ALLOWED_MIMES:
            raise UnsupportedMediaTypeError(f"Unsupported media type: {mime_type}")

        upload_source = source
        size_bytes = input_size
        width: int | None = None
        height: int | None = None
        should_close = False

        if mime_type in IMAGE_MIMES:
            try:
                optimized = await run_in_threadpool(optimize_image, source)
            except Image.DecompressionBombError as exc:
                raise MediaTooLargeError("Image exceeds maximum allowed pixels") from exc
            except (UnidentifiedImageError, OSError) as exc:
                raise InvalidImageError("Invalid or corrupted image") from exc
            upload_source = optimized.data
            width = optimized.width
            height = optimized.height
            mime_type = "image/webp"
            ext = "webp"
            should_close = True
            size_bytes = await run_in_threadpool(_get_stream_size, upload_source)

        key = f"{uuid4()}.{ext}"

        try:
            await run_in_threadpool(
                self.s3.upload_fileobj,
                upload_source,
                bucket,
                key,
                ExtraArgs={
                    "ContentType": mime_type,
                    "CacheControl": MEDIA_CACHE_CONTROL,
                },
            )
        finally:
            if should_close:
                upload_source.close()

        media = Media(
            id=uuid4(),
            bucket=bucket,
            key=key,
            mime_type=mime_type,
            size_bytes=size_bytes,
            width=width,
            height=height,
            created_at=datetime.now(UTC),
        )

        try:
            self.media.add(media)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            with suppress(Exception):
                await run_in_threadpool(self.s3.delete_object, Bucket=bucket, Key=key)
            raise

        return media

    async def delete_media(self, media_id: UUID) -> None:
        try:
            media = await self.media.delete_by_id(media_id)
        except IntegrityError as exc:
            await self.db.rollback()
            cause = getattr(exc.orig, "__cause__", None)
            pgcode = getattr(exc.orig, "pgcode", None) or getattr(cause, "pgcode", None)
            if pgcode == PG_FOREIGN_KEY_VIOLATION:
                raise MediaInUseError("Media is in use") from None
            raise

        if media is None:
            raise MediaNotFoundError("Media not found")

        await self.db.commit()

        with suppress(Exception):
            await run_in_threadpool(self.s3.delete_object, Bucket=media.bucket, Key=media.key)
