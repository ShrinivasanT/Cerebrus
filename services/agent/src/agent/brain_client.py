"""HTTP client for brain-api. Any failure becomes ``BrainUnavailableError`` (fail closed)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import httpx

from agent.ports import BrainUnavailableError, RetrievedChunk
from cb_common.http import add_trace_header, trace_headers
from cb_common.logging import get_logger

MAX_QUERY_CHARS = 1000
MAX_VERIFY_IDS = 100

log = get_logger(__name__)


class HttpBrainClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        http: httpx.AsyncClient | None = None,
        source_types: list[str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._token = token
        self._source_types = source_types
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(
            timeout=timeout, event_hooks={"request": [add_trace_header]}
        )
        self._base_url = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"HttpBrainClient(base_url={self._base_url!r}, token='***')"

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._http.post(
                f"{self._base_url}{path}",
                json=body,
                headers={"Authorization": f"Bearer {self._token}", **trace_headers()},
            )
        except httpx.HTTPError as exc:
            log.warning("brain_request_failed", path=path, error_type=type(exc).__name__)
            raise BrainUnavailableError("brain-api unreachable") from None
        if not resp.is_success:
            log.warning("brain_request_failed", path=path, status=resp.status_code)
            raise BrainUnavailableError(f"brain-api returned {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise BrainUnavailableError("brain-api returned invalid JSON") from None
        if not isinstance(data, dict):
            raise BrainUnavailableError("brain-api returned an unexpected body")
        return data

    async def search(
        self, user_id: uuid.UUID | None, query: str, limit: int
    ) -> list[RetrievedChunk]:
        body: dict[str, Any] = {
            "user_id": str(user_id) if user_id else None,
            "query": query[:MAX_QUERY_CHARS],
            "limit": limit,
        }
        if self._source_types is not None:
            body["source_types"] = self._source_types
        data = await self._post("/v1/search", body)
        try:
            return [RetrievedChunk.model_validate(item) for item in data["results"]]
        except (KeyError, TypeError, ValueError):
            raise BrainUnavailableError("brain-api returned an unexpected body") from None

    async def verify(
        self, user_id: uuid.UUID | None, chunk_ids: Sequence[uuid.UUID]
    ) -> set[uuid.UUID]:
        ids = list(dict.fromkeys(chunk_ids))
        if not ids:
            return set()
        allowed: set[uuid.UUID] = set()
        for start in range(0, len(ids), MAX_VERIFY_IDS):
            batch = ids[start : start + MAX_VERIFY_IDS]
            data = await self._post(
                "/v1/citations/verify",
                {
                    "user_id": str(user_id) if user_id else None,
                    "chunk_ids": [str(i) for i in batch],
                },
            )
            try:
                allowed.update(uuid.UUID(str(i)) for i in data["allowed"])
            except (KeyError, TypeError, ValueError):
                raise BrainUnavailableError("brain-api returned an unexpected body") from None
        return allowed
