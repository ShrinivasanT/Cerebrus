"""LLM gateway test schemas."""

from pydantic import BaseModel, Field

DEFAULT_TEST_PROMPT = "Reply with the single word: pong."


class LlmTestRequest(BaseModel):
    prompt: str = Field(default=DEFAULT_TEST_PROMPT, min_length=1, max_length=500)


class LlmTestResponse(BaseModel):
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float | None
    fallback_used: bool
