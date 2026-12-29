from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, UploadFile

from app.api.dependencies import MediaServiceDep, get_current_session
from app.schemas.media import MediaRead
from app.services.media import (
    EmptyMediaError,
    InvalidImageError,
    MediaInUseError,
    MediaNotFoundError,
    MediaTooLargeError,
    UnsupportedMediaTypeError,
)

router = APIRouter(
    prefix="/media",
    tags=["media"],
    dependencies=[Depends(get_current_session)],
)


@router.get("", response_model=list[MediaRead])
async def list_media(media: MediaServiceDep):
    return await media.list_media()


@router.post("", status_code=201, response_model=MediaRead)
async def upload_media(file: UploadFile, media: MediaServiceDep):
    try:
        return await media.upload_media(file.file)
    except EmptyMediaError:
        raise HTTPException(status_code=400, detail="Uploaded file is empty") from None
    except InvalidImageError:
        raise HTTPException(status_code=400, detail="Invalid or corrupted image") from None
    except MediaTooLargeError:
        raise HTTPException(status_code=413, detail="Uploaded file is too large") from None
    except UnsupportedMediaTypeError:
        raise HTTPException(status_code=415, detail="Unsupported media type") from None


@router.delete("/{media_id}", status_code=204)
async def delete_media(media_id: UUID, media: MediaServiceDep):
    try:
        await media.delete_media(media_id)
    except MediaNotFoundError:
        raise HTTPException(status_code=404, detail="Media not found") from None
    except MediaInUseError:
        raise HTTPException(status_code=409, detail="Media is in use") from None
