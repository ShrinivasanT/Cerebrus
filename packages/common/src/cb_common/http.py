"""Outgoing-call helpers (Phase 6): trace propagation and LLM call labelling. Frozen in wave 0.

* ``trace_headers()`` / ``add_trace_header`` put the current trace id on internal HTTP calls so
  agent → brain-api → LiteLLM share one trace.
* ``llm_extras(...)`` adds what LiteLLM records per call in its spend logs: our user id (for
  per-user cost), tags ``svc:*`` / ``step:*`` and the trace id. Never message content.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from cb_common.logging import TRACE_HEADER, trace_id_var


def trace_headers() -> dict[str, str]:
    trace_id = trace_id_var.get()
    return {TRACE_HEADER: trace_id} if trace_id else {}


async def add_trace_header(request: httpx.Request) -> None:
    """httpx request event hook: ``httpx.AsyncClient(event_hooks={"request": [add_trace_header]})``.
    Leaves an explicitly set header alone."""
    trace_id = trace_id_var.get()
    if trace_id and TRACE_HEADER not in request.headers:
        request.headers[TRACE_HEADER] = trace_id


def llm_extras(service: str, step: str, user_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Extra top-level fields for a LiteLLM /chat/completions or /embeddings body.

    ``body.update(llm_extras("agent", "answer", user_id))``. Steps in use: agent ``plan`` and
    ``answer``; brain ``embed_query``, ``embed_ingest`` and ``extract``.
    """
    extras: dict[str, Any] = {
        "metadata": {
            "tags": [f"svc:{service}", f"step:{step}"],
            "spend_logs_metadata": {"trace_id": trace_id_var.get()},
        }
    }
    if user_id is not None:
        extras["user"] = str(user_id)
    return extras


__all__ = ["add_trace_header", "llm_extras", "trace_headers"]
