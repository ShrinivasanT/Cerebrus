import uuid
from datetime import datetime

from pydantic import BaseModel


class UserOut(BaseModel):
    """Public view of a user. Never includes password_hash."""

    id: uuid.UUID
    email: str
    name: str | None
    status: str
    auth_provider: str
    roles: list[str]
    departments: list[str]
    created_at: datetime
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    onboarded_at: datetime | None = None
