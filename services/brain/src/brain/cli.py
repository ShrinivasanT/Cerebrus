"""Operator CLI: ``brain.cli {status | backfill | poll | reconcile | search-debug | search-as}``.

Each command prints exactly one JSON document on stdout, as the last output. Logs go to stderr,
so ``--json | jq`` style use and ``scripts/smoke_test.py`` can parse stdout safely.
``search-debug`` prints ids, titles and scores, never chunk or document text. ``search-as`` does
the same through the permission-aware search, connecting as ``brain_search``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import uuid
from collections.abc import Sequence
from typing import Any

import structlog
from sqlalchemy import func, select, text

from brain.access import secure_search
from brain.db import make_engine, make_session_factory
from brain.runtime import make_embedder
from brain.search import search_debug
from brain.settings import BrainSettings, SettingsError, load_brain_settings
from cb_common.db import create_engine, create_session_factory
from cb_common.jobs import INGESTION_QUEUE, JobType, SourceJob, job_envelope
from cb_common.models import Document, Source, SourceSyncState
from cb_common.queue import QueueClient
from cb_policy import AccessContext, build_access_context, deny_all

STATUSES = ("indexed", "skipped", "failed", "deleted", "pending")
QUEUE_COMMANDS = {
    "backfill": JobType.SOURCE_BACKFILL,
    "poll": JobType.SOURCE_POLL_CHANGES,
    "reconcile": JobType.SOURCE_RECONCILE,
}


class CliError(Exception):
    """A user-facing error (printed to stderr, exit code 1)."""


def configure_cli_logging(level: str) -> None:
    """Same JSON log format as the services, but on stderr."""
    numeric = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=False,
    )
    logging.basicConfig(stream=sys.stderr, level=numeric, force=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m brain.cli", description="Company Brain CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="list sources with document counts and sync state")
    for name, help_text in (
        ("backfill", "queue a full (re)load of a source"),
        ("poll", "queue a change poll for a source"),
        ("reconcile", "queue a full reconcile of a source"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("source_id", type=_uuid)
    search = sub.add_parser("search-debug", help="hybrid search; prints ids, titles and scores")
    search.add_argument("query")
    search.add_argument("--source", type=_uuid, default=None, help="limit to one source id")
    search.add_argument("--limit", type=int, default=10)
    search_as = sub.add_parser(
        "search-as", help="permission-aware search as a user (email) or 'anonymous'"
    )
    search_as.add_argument("who", metavar="email|anonymous")
    search_as.add_argument("query")
    search_as.add_argument("--limit", type=int, default=8)
    return parser


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a valid source id: {value!r}") from None


# --- commands (each returns the JSON-serializable result) ---------------------------------------


async def run_status(settings: BrainSettings) -> list[dict[str, Any]]:
    engine = make_engine(settings)
    try:
        async with make_session_factory(engine)() as session:
            counts: dict[uuid.UUID, dict[str, int]] = {}
            rows = await session.execute(
                select(Document.source_id, Document.status, func.count()).group_by(
                    Document.source_id, Document.status
                )
            )
            for source_id, status, n in rows.all():
                counts.setdefault(source_id, {})[status] = n
            sources = await session.execute(
                select(Source, SourceSyncState)
                .outerjoin(SourceSyncState, SourceSyncState.source_id == Source.id)
                .order_by(Source.created_at)
            )
            return [
                {
                    "source_id": str(src.id),
                    "name": src.name,
                    "type": src.type,
                    "enabled": src.enabled,
                    "counts": {s: counts.get(src.id, {}).get(s, 0) for s in STATUSES},
                    "last_poll_at": state.last_poll_at.isoformat()
                    if state and state.last_poll_at
                    else None,
                    "last_error": state.last_error if state else None,
                }
                for src, state in sources.all()
            ]
    finally:
        await engine.dispose()


async def run_queue_job(
    settings: BrainSettings, job_type: JobType, source_id: uuid.UUID
) -> dict[str, str]:
    """Check the source exists, then publish the job (the worker does the work)."""
    engine = make_engine(settings)
    try:
        async with make_session_factory(engine)() as session:
            if await session.get(Source, source_id) is None:
                raise CliError(f"no such source: {source_id}")
    finally:
        await engine.dispose()
    queue = QueueClient(settings.rabbitmq_url)
    await queue.connect()
    try:
        await queue.publish(INGESTION_QUEUE, job_envelope(job_type, SourceJob(source_id=source_id)))
    finally:
        await queue.close()
    return {"queued": job_type.value, "source_id": str(source_id)}


async def run_search(
    settings: BrainSettings, query: str, source_id: uuid.UUID | None, limit: int
) -> list[dict[str, Any]]:
    # In gateway mode this is one small embedding call; that is the user's explicit choice.
    embedder, http = make_embedder(settings, "embed_query")
    engine = make_engine(settings)
    try:
        async with make_session_factory(engine)() as session:
            hits = await search_debug(session, embedder, query, source_id=source_id, limit=limit)
    finally:
        await engine.dispose()
        if http is not None:
            await http.aclose()
    return [{"external_id": h.external_id, "title": h.title, "score": h.score} for h in hits]


async def _context_for(session: Any, who: str) -> AccessContext:
    """The AccessContext for an email or ``anonymous``; an unknown email is denied everything."""
    if who.strip().lower() == "anonymous":
        return await build_access_context(session, None)
    row = (
        await session.execute(
            text("SELECT id, email, status FROM control.users WHERE lower(email) = :e"),
            {"e": who.strip().lower()},
        )
    ).first()
    if row is None:
        return deny_all(None, "unknown")
    return await build_access_context(session, row[0])


async def run_search_as(
    settings: BrainSettings, who: str, query: str, limit: int
) -> list[dict[str, Any]]:
    url = os.environ.get("BRAIN_SEARCH_DATABASE_URL")
    if not url:
        raise CliError("BRAIN_SEARCH_DATABASE_URL is not set")
    embedder, http = make_embedder(settings, "embed_query")
    engine = create_engine(url)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            ctx = await _context_for(session, who)
            hits = await secure_search(session, embedder, ctx, query, limit=max(limit, 1) * 3)
    finally:
        await engine.dispose()
        if http is not None:
            await http.aclose()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for hit in hits:  # best chunk per document; hits arrive ordered by score
        if hit.external_id in seen:
            continue
        seen.add(hit.external_id)
        out.append({"external_id": hit.external_id, "title": hit.title, "score": hit.score})
    return out[: max(limit, 0)]


# --- entry point --------------------------------------------------------------------------------


async def dispatch(args: argparse.Namespace, settings: BrainSettings) -> Any:
    if args.command == "status":
        return await run_status(settings)
    if args.command in QUEUE_COMMANDS:
        return await run_queue_job(settings, QUEUE_COMMANDS[args.command], args.source_id)
    if args.command == "search-debug":
        return await run_search(settings, args.query, args.source, args.limit)
    if args.command == "search-as":
        return await run_search_as(settings, args.who, args.query, args.limit)
    raise CliError(f"unknown command {args.command!r}")  # pragma: no cover - argparse guards


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_brain_settings()
        configure_cli_logging(settings.log_level)
        result = asyncio.run(dispatch(args, settings))
    except (CliError, SettingsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
