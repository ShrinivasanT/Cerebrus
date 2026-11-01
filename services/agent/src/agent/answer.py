"""Answerers: a deterministic extractive one (default, tests) and an LLM-gateway one.

Neither verifies anything: they return a ``Draft`` and the graph's citation step decides which
markers survive. Logs never contain question, chunk or answer text.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from agent.ports import Answerer, Draft, HistoryTurn, RetrievedChunk
from agent.prompts import SYSTEM_PROMPT, build_user_message
from cb_common.http import llm_extras
from cb_common.logging import get_logger

logger = get_logger(__name__)

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_MARKER_RE = re.compile(r"\[[\d\s,]+\]")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "are",
        "was",
        "were",
        "what",
        "who",
        "whom",
        "how",
        "when",
        "where",
        "why",
        "which",
        "that",
        "this",
        "these",
        "those",
        "with",
        "from",
        "have",
        "has",
        "had",
        "does",
        "did",
        "can",
        "could",
        "would",
        "should",
        "about",
        "into",
        "your",
        "you",
        "our",
        "their",
        "there",
        "them",
        "they",
        "its",
        "not",
        "but",
        "any",
        "all",
    }
)
_MAX_SENTENCE = 300
_TOP_CHUNKS = 3


def _keywords(question: str) -> set[str]:
    return {w for w in _WORD_RE.findall(question.lower()) if len(w) > 2 and w not in _STOPWORDS}


def _sentences(text: str) -> list[str]:
    cleaned = (_MARKER_RE.sub("", s).strip() for s in _SENTENCE_SPLIT_RE.split(text))
    return [" ".join(s.split())[:_MAX_SENTENCE] for s in cleaned if s]


def _body(chunk: RetrievedChunk) -> str:
    """Chunk text without the brain's context line ("title, chevron, heading", then a blank line),
    which would otherwise out-score every real sentence on keyword overlap."""
    head, sep, rest = chunk.text.partition("\n\n")
    if sep and rest.strip() and chunk.title and head.strip().startswith(chunk.title):
        return rest
    return chunk.text


class FakeAnswerer:
    """Extractive and deterministic: from each of the top chunks the sentence sharing most words
    with the question (ties: earliest); if none share a word, the first sentence of the top
    chunk. Always cites at least one chunk when given chunks. Markers in chunk text are
    stripped so a document cannot forge a citation."""

    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
        profile: str | None = None,
    ) -> Draft:
        keywords = _keywords(question)
        picks: list[str] = []
        for n, chunk in enumerate(chunks[:_TOP_CHUNKS], start=1):
            best_score, best = 0, ""
            for sentence in _sentences(_body(chunk)):
                score = len(keywords & set(_WORD_RE.findall(sentence.lower())))
                if score > best_score:
                    best_score, best = score, sentence
            if best_score > 0:
                picks.append(f"{best} [{n}]")
        if not picks:
            for sentence in _sentences(_body(chunks[0])) if chunks else []:
                picks.append(f"{sentence} [1]")
                break
        return Draft(text=" ".join(picks))


class GatewayAnswerer:
    """Answers through the LiteLLM gateway (OpenAI-compatible ``/chat/completions``). Any
    failure is logged (status only) and handed to ``fallback`` (default ``FakeAnswerer``)."""

    def __init__(
        self,
        litellm_url: str,
        api_key: str,
        model: str = "chat-default",
        *,
        http: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
        fallback: Answerer | None = None,
    ) -> None:
        self._url = litellm_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self._model = model
        self._http = http
        self._timeout = timeout
        self._fallback: Answerer = fallback if fallback is not None else FakeAnswerer()

    def __repr__(self) -> str:
        return f"GatewayAnswerer(url={self._url!r}, model={self._model!r})"

    def _payload(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        system = SYSTEM_PROMPT + (f" {profile}" if profile else "")
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        messages.extend({"role": t.role, "content": t.text} for t in history)
        messages.append({"role": "user", "content": build_user_message(question, chunks)})
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 600,
        }
        body.update(llm_extras("agent", "answer", user_id))
        return body

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._key}"}
        if self._http is not None:
            return await self._http.post(
                self._url, json=payload, headers=headers, timeout=self._timeout
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._url, json=payload, headers=headers)

    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
        profile: str | None = None,
    ) -> Draft:
        status = "error"
        try:
            resp = await self._post(self._payload(question, history, chunks, user_id, profile))
            status = str(resp.status_code)
            if resp.is_success:
                content = resp.json()["choices"][0]["message"]["content"]
                if isinstance(content, str) and content.strip():
                    return Draft(text=content.strip())
                status = "malformed"
        except httpx.TimeoutException:
            status = "timeout"
        except httpx.HTTPError:
            status = "error"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            status = "malformed"
        logger.warning("answer_llm_failed", status=status)
        return await self._fallback.answer(question, history, chunks)


def build_answerer(
    backend: Literal["fake", "gateway"],
    *,
    litellm_url: str,
    api_key: str | None,
    model: str = "chat-default",
) -> Answerer:
    if backend == "fake":
        return FakeAnswerer()
    if not api_key:
        raise ValueError("the gateway answerer needs an API key")
    return GatewayAnswerer(litellm_url, api_key, model)
