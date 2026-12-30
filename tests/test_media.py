import io
import zipfile
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.services.media as media_service_module
from app.api.dependencies import get_auth_service, get_media_service
from app.core.security import new_token
from app.helpers.media import detect_mime_type, optimize_image
from app.models.media import Media
from app.models.user import User
from app.schemas.media import MediaRead
from app.services.auth import AuthenticationRequiredError, AuthService, CurrentSession
from app.services.media import (
    MEDIA_CACHE_CONTROL,
    EmptyMediaError,
    InvalidImageError,
    MediaInUseError,
    MediaNotFoundError,
    MediaService,
    MediaTooLargeError,
    UnsupportedMediaTypeError,
)
from tests.fakes import make_settings


def make_png_bytes(size: tuple[int, int] = (64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color="red").save(buf, format="PNG")
    return buf.getvalue()


def make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buf.getvalue()


def test_detect_mime_type_preserves_stream_position():
    buf = io.BytesIO(b"prefix" + make_png_bytes())
    buf.seek(6)

    mime_type = detect_mime_type(buf)

    assert mime_type == "image/png"
    assert buf.tell() == 6


def test_detect_mime_type_unknown_binary():
    assert detect_mime_type(io.BytesIO(b"\x00\x01\x02\x03")) == "application/octet-stream"


def test_detect_mime_type_identifies_pdf():
    buf = io.BytesIO(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
    assert detect_mime_type(buf) == "application/pdf"
    assert buf.tell() == 0


def test_detect_mime_type_rejects_empty_stream():
    with pytest.raises(ValueError, match="Empty stream"):
        detect_mime_type(io.BytesIO(b""))


def test_optimize_image_resizes_and_converts_to_webp():
    buf = io.BytesIO(make_png_bytes((3200, 1800)))

    optimized = optimize_image(buf)

    assert optimized.data.tell() == 0
    assert (optimized.width, optimized.height) == (1600, 900)
    with Image.open(optimized.data) as img:
        assert img.format == "WEBP"
        assert img.size == (1600, 900)


def test_optimize_image_preserves_portrait_orientation():
    buf = io.BytesIO(make_png_bytes((1800, 3200)))

    optimized = optimize_image(buf)

    assert (optimized.width, optimized.height) == (900, 1600)
    with Image.open(optimized.data) as img:
        assert img.format == "WEBP"
        assert img.size == (900, 1600)


def test_optimize_image_preserves_palette_png_transparency():
    palette = Image.new("RGBA", (16, 16), (255, 0, 0, 0)).convert("P")
    buf = io.BytesIO()
    palette.save(buf, format="PNG", transparency=0)

    optimized = optimize_image(buf)

    assert optimized.size_bytes == len(optimized.data.getvalue())
    with Image.open(optimized.data) as img:
        assert img.format == "WEBP"
        assert "A" in img.getbands()
        assert img.getpixel((0, 0))[3] == 0


@pytest.fixture
def media_service():
    db = AsyncMock(spec=AsyncSession)
    db.add = Mock()
    s3 = Mock()
    return MediaService(db, s3, make_settings(s3_bucket="media-bucket"))


async def test_upload_media_optimizes_image_and_saves_record(media_service):
    media = await media_service.upload_media(io.BytesIO(make_png_bytes((200, 100))))

    assert media.bucket == "media-bucket"
    assert media.key == f"{media.id}.webp"
    assert media.mime_type == "image/webp"
    assert media.size_bytes > 0
    assert media.width == 200
    assert media.height == 100
    media_service.s3.upload_fileobj.assert_called_once()
    call_args = media_service.s3.upload_fileobj.call_args
    assert call_args.args[1:] == ("media-bucket", media.key)
    assert call_args.kwargs["ExtraArgs"] == {
        "ContentType": "image/webp",
        "CacheControl": MEDIA_CACHE_CONTROL,
    }
    media_service.db.add.assert_called_once_with(media)
    media_service.db.commit.assert_awaited_once()


async def test_upload_media_keeps_pdf_as_is(media_service):
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"

    media = await media_service.upload_media(io.BytesIO(pdf_bytes))

    assert media.key == f"{media.id}.pdf"
    assert media.mime_type == "application/pdf"
    assert media.size_bytes == len(pdf_bytes)
    assert media.width is None
    assert media.height is None


async def test_upload_media_rejects_empty_stream(media_service):
    with pytest.raises(EmptyMediaError):
        await media_service.upload_media(io.BytesIO(b""))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()
    media_service.db.commit.assert_not_awaited()


async def test_upload_media_rejects_oversized_file(media_service, monkeypatch):
    monkeypatch.setattr(media_service_module, "MAX_MEDIA_SIZE_BYTES", 10)

    with pytest.raises(MediaTooLargeError):
        await media_service.upload_media(io.BytesIO(b"%PDF-1.4\n1234567890"))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        b"Plain text note\n",
        b"col1,col2\n1,2\n",
        b"<html><body><script>alert(1)</script></body></html>",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"#!/bin/sh\necho hi\n",
        b"<?xml version='1.0'?><root/>",
        make_zip_bytes(
            {
                "[Content_Types].xml": b"<Types/>",
                "word/document.xml": b"<document/>",
            }
        ),
        make_zip_bytes({"readme.txt": b"plain zip archive"}),
        b"\x00\x01\x02\x03\x04\x05",
    ],
)
async def test_upload_media_rejects_disallowed_mime_type(media_service, payload):
    with pytest.raises(UnsupportedMediaTypeError):
        await media_service.upload_media(io.BytesIO(payload))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


async def test_upload_media_rejects_corrupted_image(media_service):
    corrupted_png = make_png_bytes()[:30]

    with pytest.raises(InvalidImageError):
        await media_service.upload_media(io.BytesIO(corrupted_png))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


async def test_upload_media_rejects_decompression_bomb(media_service, monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    with pytest.raises(MediaTooLargeError):
        await media_service.upload_media(io.BytesIO(make_png_bytes((64, 64))))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


async def test_upload_media_cleans_up_s3_on_commit_error(media_service):
    media_service.db.commit.side_effect = RuntimeError("db down")

    with pytest.raises(RuntimeError, match="db down"):
        await media_service.upload_media(io.BytesIO(b"%PDF-1.4\n"))

    media_service.db.rollback.assert_awaited_once()
    uploaded_key = media_service.s3.upload_fileobj.call_args.args[2]
    media_service.s3.delete_object.assert_called_once_with(
        Bucket="media-bucket",
        Key=uploaded_key,
    )


async def test_upload_media_preserves_db_error_when_s3_cleanup_fails(media_service):
    media_service.db.commit.side_effect = RuntimeError("db down")
    media_service.s3.delete_object.side_effect = RuntimeError("s3 cleanup failed")

    with pytest.raises(RuntimeError, match="db down"):
        await media_service.upload_media(io.BytesIO(b"%PDF-1.4\n"))

    media_service.db.rollback.assert_awaited_once()
    media_service.s3.delete_object.assert_called_once()


async def test_upload_media_cleans_up_s3_even_if_rollback_fails(media_service):
    media_service.db.commit.side_effect = RuntimeError("db down")
    media_service.db.rollback.side_effect = RuntimeError("rollback failed")

    with pytest.raises(RuntimeError, match="db down"):
        await media_service.upload_media(io.BytesIO(b"%PDF-1.4\n"))

    media_service.db.rollback.assert_awaited_once()
    uploaded_key = media_service.s3.upload_fileobj.call_args.args[2]
    media_service.s3.delete_object.assert_called_once_with(
        Bucket="media-bucket",
        Key=uploaded_key,
    )


async def test_delete_media_commits_before_deleting_s3_object(media_service):
    record = Media(id=uuid4(), bucket="media-bucket", key="item.webp")
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = record
    media_service.db.execute.return_value = result

    events: list[str] = []

    async def record_commit():
        events.append("commit")

    def record_s3_delete(Bucket, Key):
        events.append("s3_delete")

    media_service.db.commit.side_effect = record_commit
    media_service.s3.delete_object.side_effect = record_s3_delete

    await media_service.delete_media(record.id)

    assert events == ["commit", "s3_delete"]
    media_service.s3.delete_object.assert_called_once_with(
        Bucket="media-bucket",
        Key="item.webp",
    )


async def test_delete_media_raises_when_missing(media_service):
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = None
    media_service.db.execute.return_value = result

    with pytest.raises(MediaNotFoundError):
        await media_service.delete_media(uuid4())

    media_service.s3.delete_object.assert_not_called()
    media_service.db.commit.assert_not_awaited()


async def test_delete_media_suppresses_s3_error_after_commit(media_service):
    record = Media(id=uuid4(), bucket="media-bucket", key="item.webp")
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = record
    media_service.db.execute.return_value = result
    media_service.s3.delete_object.side_effect = RuntimeError("s3 down")

    await media_service.delete_media(record.id)

    media_service.db.commit.assert_awaited_once()
    media_service.db.rollback.assert_not_awaited()


@pytest.mark.parametrize("stage", ["execute", "commit"])
async def test_delete_media_maps_fk_violation_to_in_use(media_service, stage):
    orig = Exception()
    orig.pgcode = "23503"
    error = IntegrityError(stage, {}, orig)
    if stage == "execute":
        media_service.db.execute.side_effect = error
    else:
        record = Media(id=uuid4(), bucket="media-bucket", key="item.webp")
        result = Mock(spec=Result)
        result.scalar_one_or_none.return_value = record
        media_service.db.execute.return_value = result
        media_service.db.commit.side_effect = error

    with pytest.raises(MediaInUseError):
        await media_service.delete_media(uuid4())

    media_service.db.rollback.assert_awaited_once()
    media_service.s3.delete_object.assert_not_called()
    if stage == "execute":
        media_service.db.commit.assert_not_awaited()


async def test_list_media_returns_records_from_repository(media_service):
    records = [
        Media(
            id=uuid4(),
            bucket="media-bucket",
            key="first.webp",
            mime_type="image/webp",
            size_bytes=100,
            width=800,
            height=600,
            created_at=datetime.now(UTC),
        ),
        Media(
            id=uuid4(),
            bucket="media-bucket",
            key="second.pdf",
            mime_type="application/pdf",
            size_bytes=200,
            width=None,
            height=None,
            created_at=datetime.now(UTC),
        ),
    ]
    result = Mock(spec=Result)
    result.scalars.return_value.all.return_value = records
    media_service.db.execute.return_value = result

    items = await media_service.list_media()

    assert items == records
    media_service.db.execute.assert_awaited_once()


@pytest.fixture
def api_media_service():
    service = AsyncMock(spec=MediaService)
    sample = MediaRead(
        id=uuid4(),
        bucket="media-bucket",
        key="photo.webp",
        mime_type="image/webp",
        size_bytes=128,
        width=64,
        height=64,
        created_at=datetime.now(UTC),
    )
    service.list_media.return_value = [sample]
    service.upload_media.return_value = sample
    return service


@pytest.fixture
def api_auth_service():
    service = AsyncMock(spec=AuthService)
    now = datetime.now(UTC)
    service.verify_session.return_value = CurrentSession(
        user=User(id=uuid4(), login="Admin", created_at=now),
    )
    return service


@pytest.fixture
async def media_client(api_media_service, api_auth_service, monkeypatch):
    from app.main import app

    monkeypatch.setattr(app.state, "settings", make_settings())
    monkeypatch.setattr(
        app,
        "dependency_overrides",
        {
            get_media_service: lambda: api_media_service,
            get_auth_service: lambda: api_auth_service,
        },
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://api.example.com",
        cookies={"__Host-session": new_token()},
    ) as client:
        yield client


async def test_api_list_media_requires_authentication(
    media_client, api_media_service, api_auth_service
):
    api_auth_service.verify_session.side_effect = AuthenticationRequiredError()
    media_client.cookies.clear()

    response = await media_client.get("/api/v1/media")

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required"}
    api_media_service.list_media.assert_not_awaited()


async def test_api_upload_media_requires_authentication(
    media_client, api_media_service, api_auth_service
):
    api_auth_service.verify_session.side_effect = AuthenticationRequiredError()
    media_client.cookies.clear()

    response = await media_client.post(
        "/api/v1/media",
        files={"file": ("photo.png", make_png_bytes(), "image/png")},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required"}
    api_media_service.upload_media.assert_not_awaited()


async def test_api_delete_media_requires_authentication(
    media_client, api_media_service, api_auth_service
):
    api_auth_service.verify_session.side_effect = AuthenticationRequiredError()
    media_client.cookies.clear()

    response = await media_client.delete(f"/api/v1/media/{uuid4()}")

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required"}
    api_media_service.delete_media.assert_not_awaited()


async def test_api_list_media_returns_200(media_client, api_media_service):
    response = await media_client.get("/api/v1/media")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["bucket"] == "media-bucket"
    assert payload[0]["key"] == "photo.webp"
    assert payload[0]["width"] == 64
    assert payload[0]["height"] == 64
    api_media_service.list_media.assert_awaited_once()


async def test_api_upload_media_returns_201(media_client, api_media_service):
    response = await media_client.post(
        "/api/v1/media",
        files={"file": ("photo.png", make_png_bytes(), "image/png")},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["bucket"] == "media-bucket"
    assert payload["key"] == "photo.webp"
    assert payload["mime_type"] == "image/webp"
    assert payload["width"] == 64
    assert payload["height"] == 64
    api_media_service.upload_media.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "status_code", "detail"),
    [
        (EmptyMediaError(), 400, "Uploaded file is empty"),
        (InvalidImageError(), 400, "Invalid or corrupted image"),
        (MediaTooLargeError(), 413, "Uploaded file is too large"),
        (UnsupportedMediaTypeError(), 415, "Unsupported media type"),
    ],
)
async def test_api_upload_media_maps_errors(
    media_client, api_media_service, error, status_code, detail
):
    api_media_service.upload_media.side_effect = error

    response = await media_client.post(
        "/api/v1/media",
        files={"file": ("bad.bin", b"data", "application/octet-stream")},
    )

    assert response.status_code == status_code
    assert response.json() == {"detail": detail}


async def test_api_delete_media_returns_204(media_client, api_media_service):
    media_id = uuid4()

    response = await media_client.delete(f"/api/v1/media/{media_id}")

    assert response.status_code == 204
    assert response.content == b""
    api_media_service.delete_media.assert_awaited_once_with(media_id)


@pytest.mark.parametrize(
    ("error", "status_code", "detail"),
    [
        (MediaNotFoundError(), 404, "Media not found"),
        (MediaInUseError(), 409, "Media is in use"),
    ],
)
async def test_api_delete_media_maps_errors(
    media_client, api_media_service, error, status_code, detail
):
    api_media_service.delete_media.side_effect = error

    response = await media_client.delete(f"/api/v1/media/{uuid4()}")

    assert response.status_code == status_code
    assert response.json() == {"detail": detail}
