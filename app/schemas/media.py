from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class MediaRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    bucket: str = Field(min_length=3, max_length=63)
    key: str = Field(min_length=1, max_length=512)
    mime_type: str = Field(min_length=1, max_length=127)
    size_bytes: int = Field(gt=0)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    created_at: datetime
