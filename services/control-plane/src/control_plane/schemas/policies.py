"""Policy schemas."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PolicyCreate(BaseModel):
    source_type: str = Field(min_length=1, max_length=200)
    role_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    max_level: str = Field(min_length=1)
    # R2: automation only tightens access, so 'allow' is the only effect for now.
    effect: Literal["allow"] = "allow"


class PolicyPatch(BaseModel):
    source_type: str | None = Field(default=None, min_length=1, max_length=200)
    role_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    max_level: str | None = Field(default=None, min_length=1)
    effect: Literal["allow"] | None = None


class PolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_type: str
    role_id: uuid.UUID | None
    department_id: uuid.UUID | None
    max_level: str
    effect: str
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
