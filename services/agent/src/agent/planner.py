"""Tool planners: a no-op fake and an LLM-gateway one with OpenAI-style tool calling.

The planner decides, per message, between the Phase 4 documents pipeline, a direct answer, read
tools and one write proposal. It NEVER executes a write (it only returns the first one for
approval) and never raises. Tool results are untrusted: they go back to the model fenced
(``build_tool_message``). Logs carry counts and statuses only, never questions, arguments or
results.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from agent.ports import (
    TOOLS_UNAVAILABLE_TEXT,
    ExecuteRead,
    HistoryTurn,
    PlanOutcome,
    ToolCall,
    ToolPlanner,
    ToolResult,
    ToolSpec,
)
from agent.prompts import TOOL_SYSTEM_PROMPT, build_tool_message
from agent.tools.catalog import is_write
from cb_common.http import llm_extras
from cb_common.logging import get_logger

logger = get_logger(__name__)

SEARCH_TOOL = "search_company_documents"
_MAX_READS_PER_ROUND = 3
_DOCS = PlanOutcome(kind="docs")


class FakePlanner:
    """Always defers to the documents pipeline. In fake mode tools are reached via /tool."""

    async def plan(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        tools: Sequence[ToolSpec],
        execute_read: ExecuteRead,
        user_id: uuid.UUID | None = None,
        context: str | None = None,
    ) -> PlanOutcome:
        return _DOCS


class _PlannerError(Exception):
    """Internal: an HTTP or parse failure (status only, no content)."""


def _function_def(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


_SEARCH_DEF = _function_def(
    SEARCH_TOOL,
    "Search the company's documents. Use it for any question about company knowledge.",
    {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "What to look for."}},
        "required": ["query"],
    },
)


def _parse_arguments(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


class _Call:
    __slots__ = ("arguments", "id", "name")

    def __init__(self, id_: str, name: str, arguments: dict[str, Any] | None) -> None:
        self.id = id_
        self.name = name
        self.arguments = arguments  # None: unparseable


class GatewayPlanner:
    """Plans through the LiteLLM gateway (OpenAI-compatible ``/chat/completions`` with tools).

    Any HTTP or parse failure returns ``docs`` if no tool ran yet, else an ``answer`` with
    ``TOOLS_UNAVAILABLE_TEXT``."""

    def __init__(
        self,
        litellm_url: str,
        api_key: str,
        model: str = "chat-default",
        *,
        http: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
        max_rounds: int = 3,
    ) -> None:
        self._url = litellm_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self._model = model
        self._http = http
        self._timeout = timeout
        self._max_rounds = max_rounds

    def __repr__(self) -> str:
        return f"GatewayPlanner(url={self._url!r}, model={self._model!r})"

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._key}"}
        if self._http is not None:
            return await self._http.post(
                self._url, json=payload, headers=headers, timeout=self._timeout
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._url, json=payload, headers=headers)

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        tool_defs: list[dict[str, Any]],
        tool_choice: Literal["auto", "none"],
        user_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "tools": tool_defs,
            "tool_choice": tool_choice,
            "temperature": 0.2,
            "max_tokens": 600,
        }
        payload.update(llm_extras("agent", "plan", user_id))
        try:
            resp = await self._post(payload)
        except httpx.TimeoutException:
            raise _PlannerError("timeout") from None
        except httpx.HTTPError:
            raise _PlannerError("error") from None
        if not resp.is_success:
            raise _PlannerError(str(resp.status_code))
        try:
            message = resp.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise _PlannerError("malformed") from None
        if not isinstance(message, dict):
            raise _PlannerError("malformed")
        return message

    @staticmethod
    def _calls(message: dict[str, Any]) -> list[_Call]:
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise _PlannerError("malformed")
        calls: list[_Call] = []
        for raw in raw_calls:
            try:
                fn = raw["function"]
                name = fn["name"]
                arguments = _parse_arguments(fn.get("arguments"))
                call_id = raw.get("id")
            except (KeyError, TypeError, AttributeError):
                raise _PlannerError("malformed") from None
            if not isinstance(name, str):
                raise _PlannerError("malformed")
            calls.append(
                _Call(
                    call_id if isinstance(call_id, str) and call_id else uuid.uuid4().hex,
                    name,
                    arguments,
                )
            )
        return calls

    @staticmethod
    def _content(message: dict[str, Any]) -> str:
        content = message.get("content")
        return content.strip() if isinstance(content, str) else ""

    async def plan(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        tools: Sequence[ToolSpec],
        execute_read: ExecuteRead,
        user_id: uuid.UUID | None = None,
        context: str | None = None,
    ) -> PlanOutcome:
        used: list[str] = []
        rounds = [0]
        try:
            outcome = await self._plan(
                question, history, tools, execute_read, used, user_id, rounds, context
            )
            return outcome.model_copy(update={"rounds": rounds[0]})
        except _PlannerError as exc:
            logger.warning("planner_failed", status=str(exc), tools_used=len(used))
        except Exception:
            logger.warning("planner_failed", status="unexpected", tools_used=len(used))
        if used:
            return PlanOutcome(
                kind="answer", text=TOOLS_UNAVAILABLE_TEXT, used_tools=used, rounds=rounds[0]
            )
        return _DOCS.model_copy(update={"rounds": rounds[0]})

    async def _plan(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        tools: Sequence[ToolSpec],
        execute_read: ExecuteRead,
        used: list[str],
        user_id: uuid.UUID | None,
        rounds: list[int],
        context: str | None = None,
    ) -> PlanOutcome:
        specs = {t.slug: t for t in tools}
        tool_defs = [_function_def(t.slug, t.description, t.parameters) for t in tools]
        tool_defs.append(_SEARCH_DEF)
        system = TOOL_SYSTEM_PROMPT + (f" {context}" if context else "")
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        messages.extend({"role": t.role, "content": t.text} for t in history)
        messages.append({"role": "user", "content": question})

        for round_no in range(self._max_rounds):
            rounds[0] += 1
            message = await self._complete(messages, tool_defs, "auto", user_id)
            calls = self._calls(message)
            content = self._content(message)
            if not calls:
                if content:
                    return PlanOutcome(kind="answer", text=content, used_tools=list(used))
                if round_no == 0:
                    return _DOCS
                return PlanOutcome(
                    kind="answer", text=TOOLS_UNAVAILABLE_TEXT, used_tools=list(used)
                )
            outcome = self._decide(calls, specs, content, used)
            if outcome is not None:
                return outcome
            logger.info("planner_round", round=round_no, calls=len(calls))
            messages.append(
                {
                    "role": "assistant",
                    "content": content or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {
                                "name": c.name,
                                "arguments": json.dumps(c.arguments or {}),
                            },
                        }
                        for c in calls
                    ],
                }
            )
            reads = 0
            for c in calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": c.id,
                        "content": await self._run_read(c, specs, execute_read, used, reads),
                    }
                )
                if c.name in specs and c.arguments is not None:
                    reads += 1

        rounds[0] += 1
        message = await self._complete(messages, tool_defs, "none", user_id)
        content = self._content(message)
        return PlanOutcome(
            kind="answer", text=content or TOOLS_UNAVAILABLE_TEXT, used_tools=list(used)
        )

    @staticmethod
    def _decide(
        calls: list[_Call], specs: dict[str, ToolSpec], content: str, used: list[str]
    ) -> PlanOutcome | None:
        """``docs`` if the search pseudo-tool is called, ``propose`` for the first valid write
        (in response order), else None (run the reads). Never executes anything."""
        for c in calls:
            if c.name == SEARCH_TOOL:
                return _DOCS
            spec = specs.get(c.name)
            if spec is not None and (spec.write or is_write(c.name)) and c.arguments is not None:
                return PlanOutcome(
                    kind="propose",
                    text=content or None,
                    proposal=ToolCall(slug=c.name, arguments=c.arguments),
                    used_tools=list(used),
                )
        return None

    @staticmethod
    async def _run_read(
        call: _Call,
        specs: dict[str, ToolSpec],
        execute_read: ExecuteRead,
        used: list[str],
        reads_so_far: int,
    ) -> str:
        """The tool message for one call. Only reads run; everything else is an error message."""
        spec = specs.get(call.name)
        if spec is None:
            return build_tool_message(ToolResult(ok=False, error="unknown tool"))
        if call.arguments is None:
            return build_tool_message(ToolResult(ok=False, error="arguments are not valid JSON"))
        if spec.write or is_write(call.name):
            return build_tool_message(ToolResult(ok=False, error="needs approval; not run"))
        if reads_so_far >= _MAX_READS_PER_ROUND:
            return build_tool_message(ToolResult(ok=False, error="too many calls; not run"))
        try:
            result = await execute_read(ToolCall(slug=call.name, arguments=call.arguments))
        except Exception:
            result = ToolResult(ok=False, error="unavailable")
        used.append(call.name)
        return build_tool_message(result)


def build_planner(
    backend: Literal["fake", "gateway"],
    *,
    litellm_url: str,
    api_key: str | None,
    model: str = "chat-default",
) -> ToolPlanner:
    if backend == "fake":
        return FakePlanner()
    if not api_key:
        raise ValueError("the gateway planner needs an API key")
    return GatewayPlanner(litellm_url, api_key, model)


__all__ = ["SEARCH_TOOL", "FakePlanner", "GatewayPlanner", "build_planner"]
