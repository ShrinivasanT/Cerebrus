"""Audit log schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: str | None
    metadata: dict[str, Any] = Field(validation_alias="meta")
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntry]
    limit: int
    offset: int
