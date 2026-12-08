import io
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from PIL import Image
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.config as config_module
import app.services.media as media_service_module
from app.api.dependencies import get_auth_service, get_media_service
from app.core.security import new_token
from app.helpers.media import detect_file_type, optimize_image
from app.models.media import Media
from app.schemas.media import MediaRead
from app.schemas.user import UserRead
from app.services.auth import AuthenticationRequiredError, AuthService, CurrentSession
from app.services.media import (
    MEDIA_CACHE_CONTROL,
    EmptyMediaError,
    InvalidImageError,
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


def test_detect_file_type_preserves_stream_position():
    buf = io.BytesIO(b"prefix" + make_png_bytes())
    buf.seek(6)

    file_type = detect_file_type(buf)

    assert file_type == ("image/png", "png")
    assert buf.tell() == 6


def test_detect_file_type_unknown_binary_returns_empty_ext():
    file_type = detect_file_type(io.BytesIO(b"\x00\x01\x02\x03"))
    assert file_type == ("application/octet-stream", "")


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        (
            {
                "[Content_Types].xml": b"<Types/>",
                "word/document.xml": b"<document/>",
            },
            (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "docx",
            ),
        ),
        (
            {
                "[Content_Types].xml": b"<Types/>",
                "xl/workbook.xml": b"<workbook/>",
            },
            (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "xlsx",
            ),
        ),
        (
            {"mimetype": b"application/vnd.oasis.opendocument.text"},
            ("application/vnd.oasis.opendocument.text", "odt"),
        ),
    ],
)
def test_detect_file_type_identifies_zip_office_documents(entries, expected):
    buf = io.BytesIO(make_zip_bytes(entries))
    file_type = detect_file_type(buf)
    assert file_type == expected
    assert buf.tell() == 0


def test_detect_file_type_rejects_empty_stream():
    with pytest.raises(ValueError, match="Empty stream"):
        detect_file_type(io.BytesIO(b""))


def test_optimize_image_resizes_and_converts_to_webp():
    buf = io.BytesIO(make_png_bytes((3200, 1800)))

    optimized = optimize_image(buf)

    assert optimized.tell() == 0
    with Image.open(optimized) as img:
        assert img.format == "WEBP"
        assert img.size == (1600, 900)


@pytest.fixture
def media_service():
    db = AsyncMock(spec=AsyncSession)
    db.add = Mock()
    s3 = Mock()
    return MediaService(db, s3, make_settings(s3_bucket="media-bucket"))


async def test_upload_media_optimizes_image_and_saves_record(media_service):
    media = await media_service.upload_media(
        io.BytesIO(make_png_bytes((200, 100))),
        original_filename="avatar.png",
    )

    assert media.bucket == "media-bucket"
    assert media.key.endswith(".webp")
    assert media.mime_type == "image/webp"
    assert media.size_bytes > 0
    assert media.original_filename == "avatar.png"
    media_service.s3.upload_fileobj.assert_called_once()
    call_args = media_service.s3.upload_fileobj.call_args
    assert call_args.args[1:] == ("media-bucket", media.key)
    assert call_args.kwargs["ExtraArgs"] == {
        "ContentType": "image/webp",
        "CacheControl": MEDIA_CACHE_CONTROL,
    }
    media_service.db.add.assert_called_once_with(media)
    media_service.db.commit.assert_awaited_once()


async def test_upload_media_keeps_non_image_file_as_is(media_service):
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"

    media = await media_service.upload_media(io.BytesIO(pdf_bytes), original_filename="doc.pdf")

    assert media.key.endswith(".pdf")
    assert media.mime_type == "application/pdf"
    assert media.size_bytes == len(pdf_bytes)
    assert media.original_filename == "doc.pdf"


@pytest.mark.parametrize(
    ("payload", "filename", "expected_ext", "expected_mime"),
    [
        (
            make_zip_bytes(
                {
                    "[Content_Types].xml": b"<Types/>",
                    "word/document.xml": b"<document/>",
                }
            ),
            "contract.docx",
            ".docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (b"col1,col2\n1,2\n", "report.csv", ".csv", "text/csv"),
        (b"Plain text note\n", "notes.txt", ".txt", "text/plain"),
    ],
)
async def test_upload_media_accepts_safe_documents(
    media_service, payload, filename, expected_ext, expected_mime
):
    media = await media_service.upload_media(io.BytesIO(payload), original_filename=filename)

    assert media.key.endswith(expected_ext)
    assert media.mime_type == expected_mime
    assert media.size_bytes == len(payload)
    assert media.original_filename == filename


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
        b"<html><body><script>alert(1)</script></body></html>",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"#!/bin/sh\necho hi\n",
        b"<?xml version='1.0'?><root/>",
        make_zip_bytes({"readme.txt": b"plain zip archive"}),
        b"\x00\x01\x02\x03\x04\x05",
    ],
)
async def test_upload_media_rejects_disallowed_mime_type(media_service, payload):
    with pytest.raises(UnsupportedMediaTypeError):
        await media_service.upload_media(io.BytesIO(payload))

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


@pytest.mark.parametrize("filename", ["page.html", "vector.svg", "script.sh", "app.exe"])
async def test_upload_media_rejects_dangerous_filename_extension(media_service, filename):
    with pytest.raises(UnsupportedMediaTypeError):
        await media_service.upload_media(io.BytesIO(b"hello world"), original_filename=filename)

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


async def test_upload_media_rejects_corrupted_image(media_service):
    corrupted_png = make_png_bytes()[:30]

    with pytest.raises(InvalidImageError):
        await media_service.upload_media(io.BytesIO(corrupted_png), original_filename="bad.png")

    media_service.s3.upload_fileobj.assert_not_called()
    media_service.db.add.assert_not_called()


async def test_upload_media_rejects_decompression_bomb(media_service, monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    with pytest.raises(MediaTooLargeError):
        await media_service.upload_media(
            io.BytesIO(make_png_bytes((64, 64))), original_filename="bomb.png"
        )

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


async def test_delete_media_removes_db_row_and_s3_object(media_service):
    record = Media(id=uuid4(), bucket="media-bucket", key="item.webp")
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = record
    media_service.db.execute.return_value = result

    await media_service.delete_media(record.id)

    media_service.s3.delete_object.assert_called_once_with(
        Bucket="media-bucket",
        Key="item.webp",
    )
    media_service.db.commit.assert_awaited_once()


async def test_delete_media_raises_when_missing(media_service):
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = None
    media_service.db.execute.return_value = result

    with pytest.raises(MediaNotFoundError):
        await media_service.delete_media(uuid4())

    media_service.s3.delete_object.assert_not_called()
    media_service.db.commit.assert_not_awaited()


async def test_delete_media_rolls_back_on_s3_error(media_service):
    record = Media(id=uuid4(), bucket="media-bucket", key="item.webp")
    result = Mock(spec=Result)
    result.scalar_one_or_none.return_value = record
    media_service.db.execute.return_value = result
    media_service.s3.delete_object.side_effect = RuntimeError("s3 down")

    with pytest.raises(RuntimeError, match="s3 down"):
        await media_service.delete_media(record.id)

    media_service.db.rollback.assert_awaited_once()
    media_service.db.commit.assert_not_awaited()


async def test_list_media_returns_records_from_repository(media_service):
    records = [
        Media(
            id=uuid4(),
            bucket="media-bucket",
            key="first.webp",
            mime_type="image/webp",
            size_bytes=100,
            created_at=datetime.now(UTC),
        ),
        Media(
            id=uuid4(),
            bucket="media-bucket",
            key="second.pdf",
            mime_type="application/pdf",
            size_bytes=200,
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
        original_filename="photo.png",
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
        user=UserRead(id=uuid4(), login="Admin", created_at=now),
        session_expires_at=now + timedelta(hours=1),
    )
    return service


@pytest.fixture
async def media_client(api_media_service, api_auth_service, monkeypatch):
    settings = make_settings()
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    from app.main import app

    cors = next(item for item in app.user_middleware if item.cls is CORSMiddleware)
    trusted_host = next(item for item in app.user_middleware if item.cls is TrustedHostMiddleware)
    monkeypatch.setitem(cors.kwargs, "allow_origins", settings.allowed_origins)
    monkeypatch.setitem(trusted_host.kwargs, "allowed_hosts", settings.allowed_hosts)
    monkeypatch.setattr(app, "middleware_stack", None)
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
    assert payload["original_filename"] == "photo.png"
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


async def test_api_delete_missing_media_returns_404(media_client, api_media_service):
    api_media_service.delete_media.side_effect = MediaNotFoundError()

    response = await media_client.delete(f"/api/v1/media/{uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Media not found"}
