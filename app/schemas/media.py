from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class MediaRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    bucket: str = Field(min_length=3, max_length=63)
    key: str = Field(min_length=1, max_length=512)
    mime_type: str = Field(min_length=1, max_length=127)
    size_bytes: int = Field(ge=0)
    original_filename: str | None = Field(default=None, max_length=255)
    created_at: datetime
