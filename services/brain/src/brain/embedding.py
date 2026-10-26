"""Embedders: a gateway-backed one (LiteLLM, OpenAI-compatible) and a deterministic fake.

Tests and the default config use `FakeEmbedder`, so no embedding provider is ever called
unless `EMBEDDINGS_BACKEND=gateway` is set on purpose. The gateway key is only sent as a
Bearer header configured on the `httpx.AsyncClient`; errors never include it, the request
body or the response body.
"""

import hashlib
import math
import random
import re
from collections.abc import Sequence
from typing import Any, Literal, Protocol

import httpx

from cb_common.http import llm_extras


class EmbeddingError(Exception):
    """Embedding failed (message is safe to log: no keys, no text)."""


class Embedder(Protocol):
    model: str
    dim: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class GatewayEmbedder:
    """Posts batches to `/v1/embeddings`, preserving input order via the response `index`."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        dim: int,
        batch_size: int = 64,
        model_alias: str = "embedding",
        model_name: str,
        step: str = "embed_ingest",
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self._http = http
        self.dim = dim
        self._batch_size = batch_size
        self._alias = model_alias
        # The real model, stored per chunk (the alias is what the gateway routes on).
        self.model = model_name
        # Labels each call in the gateway's spend logs: ``embed_ingest`` or ``embed_query``.
        self._step = step

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            out.extend(await self._embed_batch(batch))
        return out

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        try:
            body: dict[str, Any] = {"model": self._alias, "input": batch}
            body.update(llm_extras("brain", self._step))
            resp = await self._http.post("/v1/embeddings", json=body)
        except httpx.HTTPError:
            raise EmbeddingError("embedding gateway unreachable") from None
        if not resp.is_success:
            raise EmbeddingError(f"embedding gateway error (status {resp.status_code})")
        try:
            data: list[dict[str, Any]] = resp.json()["data"]
            ordered = sorted(data, key=lambda item: int(item["index"]))
            vectors = [[float(x) for x in item["embedding"]] for item in ordered]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise EmbeddingError("embedding gateway returned an unexpected response") from None
        if len(vectors) != len(batch):
            raise EmbeddingError("embedding gateway returned the wrong number of vectors")
        if any(len(v) != self.dim for v in vectors):
            raise EmbeddingError(f"embedding dimension mismatch (expected {self.dim})")
        return vectors


_WORD = re.compile(r"\w+", re.UNICODE)
_BOW_SLOTS = 3  # dimensions each word token hashes into
_BOW_WEIGHT = 2.0  # word overlap dominates the random component


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return vec
    return [x / norm for x in vec]


class FakeEmbedder:
    """Deterministic unit vectors; texts that share words are more similar than unrelated ones."""

    model = "fake-embedding"

    def __init__(self, dim: int = 1536) -> None:
        self.dim = dim
        self.calls = 0  # number of embed() calls
        self.inputs = 0  # total texts embedded

    def _vector(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        rng = random.Random(int.from_bytes(digest, "big"))
        noise = _normalize([rng.gauss(0.0, 1.0) for _ in range(self.dim)])
        bow = [0.0] * self.dim
        for word in _WORD.findall(text.lower()):
            h = hashlib.sha256(word.encode("utf-8")).digest()
            for slot in range(_BOW_SLOTS):
                idx = int.from_bytes(h[slot * 4 : slot * 4 + 4], "big") % self.dim
                bow[idx] += 1.0
        bow = _normalize(bow)
        return _normalize([_BOW_WEIGHT * b + n for b, n in zip(bow, noise, strict=True)])

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.inputs += len(texts)
        return [self._vector(t) for t in texts]


def build_embedder(
    backend: Literal["fake", "gateway"],
    *,
    http: httpx.AsyncClient | None,
    dim: int,
    model_name: str,
    step: str = "embed_ingest",
) -> Embedder:
    if backend == "fake":
        return FakeEmbedder(dim)
    if http is None:
        raise ValueError("the gateway embedder needs an httpx client")
    return GatewayEmbedder(http, dim=dim, model_name=model_name, step=step)
