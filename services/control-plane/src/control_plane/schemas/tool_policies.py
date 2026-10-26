"""Tool policy schemas."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolPolicyCreate(BaseModel):
    toolkit: str = Field(min_length=1, max_length=64)
    role_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    access: Literal["read", "write"]


class ToolPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    toolkit: str
    role_id: uuid.UUID | None
    department_id: uuid.UUID | None
    access: str
    created_by: uuid.UUID | None
    created_at: datetime
