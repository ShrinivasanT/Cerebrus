import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class IdentityCreate(BaseModel):
    user_id: uuid.UUID
    provider: str = Field(min_length=1, max_length=50)
    external_id: str = Field(min_length=1, max_length=512)


class IdentityOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    provider: str
    external_id: str
    created_at: datetime
