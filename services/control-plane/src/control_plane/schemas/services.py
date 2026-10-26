"""Service status schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ServiceState = Literal["applied", "pending", "error", "never"]


class ServiceOut(BaseModel):
    service: str
    current_revision: int
    applied_revision: int | None
    ok: bool | None
    error_code: str | None
    reported_at: datetime | None
    state: ServiceState
    # None = not probed (brain workers have no HTTP port).
    healthy: bool | None
    # False for services that only report health (brain-api, control-plane).
    polls: bool
