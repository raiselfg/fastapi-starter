from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MediaRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    bucket: str
    key: str
    mime_type: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    created_at: datetime
