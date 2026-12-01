import io
from datetime import UTC, datetime
from typing import BinaryIO
from uuid import UUID, uuid4

from PIL import Image, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.helpers.media import detect_file_type, optimize_image
from app.models.media import Media
from app.repository.media import MediaRepository

IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/avif"}
ALLOWED_MIMES = IMAGE_MIMES | {"application/pdf"}
MAX_MEDIA_SIZE_BYTES = 10 * 1024 * 1024
MEDIA_CACHE_CONTROL = "public, max-age=31536000, immutable"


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


def _get_stream_size(source: BinaryIO) -> int:
    source.seek(0, io.SEEK_END)
    size = source.tell()
    source.seek(0)
    return size


class MediaService:
    def __init__(self, db: AsyncSession, s3, settings: Settings) -> None:
        self.db = db
        self.media = MediaRepository(db)
        self.s3 = s3
        self.settings = settings

    async def upload_media(
        self,
        source: BinaryIO,
        original_filename: str | None = None,
    ) -> Media:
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
        should_close = False

        if mime_type in IMAGE_MIMES:
            try:
                upload_source = await run_in_threadpool(optimize_image, source)
            except Image.DecompressionBombError as exc:
                raise MediaTooLargeError("Image exceeds maximum allowed pixels") from exc
            except (UnidentifiedImageError, OSError) as exc:
                raise InvalidImageError("Invalid or corrupted image") from exc
            mime_type = "image/webp"
            ext = "webp"
            should_close = True
            size_bytes = await run_in_threadpool(_get_stream_size, upload_source)

        key = f"{uuid4()}.{ext}" if ext else str(uuid4())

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
            original_filename=original_filename[:255] if original_filename else None,
            created_at=datetime.now(UTC),
        )

        try:
            self.media.add(media)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            await run_in_threadpool(self.s3.delete_object, Bucket=bucket, Key=key)
            raise

        return media

    async def delete_media(self, media_id: UUID) -> None:
        media = await self.media.delete_by_id(media_id)
        if media is None:
            raise MediaNotFoundError("Media not found")

        try:
            await run_in_threadpool(self.s3.delete_object, Bucket=media.bucket, Key=media.key)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
