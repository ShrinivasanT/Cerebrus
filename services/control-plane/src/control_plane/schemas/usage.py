"""Usage and cost schemas (read-only; from the cb_obs views)."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel


class ServiceSpend(BaseModel):
    key_alias: str
    spend: float
    requests: int


class ModelSpend(BaseModel):
    model_group: str
    spend: float
    requests: int


class UsageSummary(BaseModel):
    days: int
    spend: float
    prompt_tokens: int
    completion_tokens: int
    requests: int
    failed: int
    by_service: list[ServiceSpend]
    by_model: list[ModelSpend]


class DailyUsage(BaseModel):
    day: date
    group: str
    spend: float
    prompt_tokens: int
    completion_tokens: int
    requests: int
    failed: int


class UserUsage(BaseModel):
    user_id: uuid.UUID
    email: str | None
    spend: float
    requests: int
    tokens: int


class KeyBudget(BaseModel):
    key_alias: str
    spend: float
    max_budget: float | None
    budget_duration: str | None
    budget_reset_at: datetime | None
