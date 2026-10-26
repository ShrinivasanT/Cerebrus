"""Small async client for the LiteLLM proxy (chat completion smoke test).

TODO(phase-6): provider keys move from env to the secrets vault.
The gateway key is only ever sent as a Bearer header; it never appears in errors or logs.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import HTTPException, status

from control_plane.deps import SettingsDep

PRIMARY_MODEL = "chat-default"
FALLBACK_MODEL = "chat-fallback"
COST_HEADER = "x-litellm-response-cost"
NO_MODEL_DETAIL = "no chat model configured: set a provider key and DEFAULT_CHAT_MODEL"


class GatewayError(Exception):
    """Gateway unreachable or returned an unexpected error (message is safe to show)."""


class NoChatModelError(GatewayError):
    """The gateway has no usable chat model."""


@dataclass(frozen=True, slots=True)
class ChatResult:
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float | None
    fallback_used: bool


def _cost(headers: httpx.Headers) -> float | None:
    raw = headers.get(COST_HEADER)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


class LLMClient:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def _available_models(self) -> set[str]:
        try:
            resp = await self._http.get("/v1/models")
        except httpx.HTTPError:
            raise GatewayError("LLM gateway unreachable") from None
        if resp.status_code != 200:
            return set()
        try:
            data: list[dict[str, Any]] = resp.json().get("data", [])
            return {str(m.get("id")) for m in data}
        except (ValueError, AttributeError):
            return set()

    async def _complete(self, model: str, prompt: str, user: str) -> httpx.Response:
        try:
            return await self._http.post(
                "/chat/completions",
                json={
                    "model": model,
                    "user": user,
                    "max_tokens": 32,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        except httpx.HTTPError:
            raise GatewayError("LLM gateway unreachable") from None

    @staticmethod
    def _parse(resp: httpx.Response, *, fallback_used: bool) -> ChatResult:
        try:
            body = resp.json()
            usage = body.get("usage") or {}
            return ChatResult(
                model=str(body["model"]),
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
                total_tokens=int(usage.get("total_tokens", 0)),
                cost_usd=_cost(resp.headers),
                fallback_used=fallback_used,
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise GatewayError("LLM gateway returned an unexpected response") from None

    async def chat_test(self, prompt: str, user: str) -> ChatResult:
        resp = await self._complete(PRIMARY_MODEL, prompt, user)
        if resp.is_success:
            return self._parse(resp, fallback_used=False)
        models = await self._available_models()
        if PRIMARY_MODEL not in models and FALLBACK_MODEL in models:
            retry = await self._complete(FALLBACK_MODEL, prompt, user)
            if retry.is_success:
                return self._parse(retry, fallback_used=True)
            raise GatewayError(f"LLM gateway error (status {retry.status_code})")
        if PRIMARY_MODEL not in models and FALLBACK_MODEL not in models:
            raise NoChatModelError(NO_MODEL_DETAIL)
        raise GatewayError(f"LLM gateway error (status {resp.status_code})")


async def get_llm_client(settings: SettingsDep) -> AsyncIterator[LLMClient]:
    """Per-request client. Tests override this dependency with a MockTransport-backed one."""
    key = settings.litellm_control_plane_key
    if key is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "LLM gateway key not configured")
    async with httpx.AsyncClient(
        base_url=settings.litellm_url,
        headers={"Authorization": f"Bearer {key.get_secret_value()}"},
        timeout=httpx.Timeout(30.0, connect=5.0),
    ) as http:
        yield LLMClient(http)
