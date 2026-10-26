"""Brain API: internal permission-aware search over the brain.

Every ``/v1`` request runs in one transaction: build the access context for the caller, then call
a ``brain.access`` function, which applies the context itself (R1, R3). A caller with an empty
context (unknown, pending or disabled user) gets exactly the response of "no matches" (R5).
"""

import hmac
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.access import (
    ChunkHit,
    GraphResult,
    graph_neighbors,
    secure_search,
    verify_citations,
)
from brain.embedding import Embedder, EmbeddingError, build_embedder
from brain_api.settings import BrainApiSettings, load_brain_api_settings
from cb_common.db import create_engine, create_session_factory
from cb_common.health import Check, build_health_router, gateway_check
from cb_common.logging import TraceIdMiddleware, configure_logging, get_logger
from cb_common.spans import NullSpanRecorder, SpanRecorder
from cb_policy import AccessContext, build_access_context

SERVICE = "brain-api"
MAX_BODY_BYTES = 64 * 1024
EMBED_TIMEOUT_SECONDS = 15.0

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class SearchRequest(BaseModel):
    user_id: UUID | None
    query: Annotated[str, Field(min_length=1, max_length=1000)]
    limit: Annotated[int, Field(ge=1, le=20)] = 8
    source_types: list[str] | None = None


class SearchResponse(BaseModel):
    results: list[ChunkHit]


class VerifyRequest(BaseModel):
    user_id: UUID | None
    chunk_ids: Annotated[list[UUID], Field(max_length=100)]


class VerifyResponse(BaseModel):
    allowed: list[UUID]


class NeighborsRequest(BaseModel):
    user_id: UUID | None
    entity: Annotated[str, Field(min_length=1, max_length=500)]
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Pure ASGI: reject by Content-Length up front, and count streamed bytes as a backstop."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for key, value in scope.get("headers", []):
            if key == b"content-length":
                try:
                    too_large = int(value) > self.max_bytes
                except ValueError:
                    too_large = True
                if too_large:
                    await Response(status_code=413)(scope, receive, send)
                    return
                break

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if started:
                raise
            await Response(status_code=413)(scope, receive, send)


class BearerAuthMiddleware:
    """Pure ASGI: every ``/v1/*`` request needs the bearer token, else 401 with an empty body.

    Runs before any parsing, so unauthenticated callers learn nothing about the routes."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/v1"):
            supplied = b""
            for key, value in scope.get("headers", []):
                if key == b"authorization":
                    scheme, _, rest = value.partition(b" ")
                    if scheme.lower() == b"bearer":
                        supplied = rest.strip()
                    break
            if not hmac.compare_digest(supplied, self._token):
                await Response(status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without FastAPI's default ``input``/``ctx`` echo (queries must not come back)."""
    errors = [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


def create_app(
    settings: BrainApiSettings | None = None,
    *,
    embedder: Embedder | None = None,
    session_factory: SessionFactory | None = None,
    spans: SpanRecorder | None = None,
) -> FastAPI:
    """``embedder``, ``session_factory`` and ``spans`` are injectable for tests; by default they
    are built from ``settings`` (gateway client, a ``brain_search`` engine and an SQL span
    recorder). Injecting a session factory without ``spans`` records no spans."""
    cfg = settings or load_brain_api_settings()
    configure_logging(SERVICE, cfg.log_level)
    log = get_logger(__name__)

    http: httpx.AsyncClient | None = None
    if embedder is None:
        if cfg.embeddings_backend == "gateway":
            assert cfg.litellm_brain_key is not None  # enforced by the settings validator
            http = httpx.AsyncClient(
                base_url=cfg.litellm_url,
                headers={"Authorization": f"Bearer {cfg.litellm_brain_key.get_secret_value()}"},
                timeout=EMBED_TIMEOUT_SECONDS,
            )
        embedder = build_embedder(
            cfg.embeddings_backend,
            http=http,
            dim=cfg.embedding_dim,
            model_name=cfg.embedding_model or "",
            step="embed_query",
        )
    embed: Embedder = embedder

    engine = None
    if session_factory is None:
        engine = create_engine(cfg.database_url)
        session_factory = create_session_factory(engine)
        if spans is None:
            from cb_common.span_recorder import SqlSpanRecorder

            spans = SqlSpanRecorder(session_factory, SERVICE)
    sessions: SessionFactory = session_factory
    recorder: SpanRecorder = spans or NullSpanRecorder()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info("brain_api_started", app_env=cfg.app_env, backend=cfg.embeddings_backend)
        try:
            yield
        finally:
            if http is not None:
                await http.aclose()
            if engine is not None:
                await engine.dispose()

    docs = cfg.app_env == "development"
    app = FastAPI(
        title="Company Brain API",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = cfg
    app.add_exception_handler(RequestValidationError, _validation_error_handler)  # type: ignore[arg-type]

    # Added last runs first: trace id, then the body cap, then auth, then routing.
    app.add_middleware(BearerAuthMiddleware, token=cfg.brain_api_token.get_secret_value())
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(TraceIdMiddleware)

    async def database_ready() -> None:
        async with sessions() as session:
            await session.execute(text("SELECT 1"))

    checks: dict[str, Check] = {"db": database_ready}
    if cfg.embeddings_backend == "gateway":
        checks["gateway"] = gateway_check(cfg.litellm_url)
    app.include_router(build_health_router(checks))

    @asynccontextmanager
    async def request_context(
        user_id: UUID | None,
    ) -> AsyncIterator[tuple[AsyncSession, AccessContext]]:
        """One transaction per request; the context is built inside it."""
        async with sessions() as session, session.begin():
            ctx = await build_access_context(session, user_id)
            yield session, ctx

    def done(route: str, user_id: UUID | None, started: float, **fields: Any) -> None:
        log.info(
            "brain_api_request",
            route=route,
            user_id=str(user_id) if user_id else None,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            **fields,
        )

    @app.post("/v1/search")
    async def search(body: SearchRequest) -> SearchResponse:
        started = time.perf_counter()
        hits: list[ChunkHit] = []
        async with (
            recorder.span(
                "brain.search", user_id=body.user_id, side="server", query_len=len(body.query)
            ) as sp,
            request_context(body.user_id) as (session, ctx),
        ):
            if not ctx.is_empty:
                try:
                    hits = await secure_search(
                        session,
                        embed,
                        ctx,
                        body.query,
                        source_types=body.source_types,
                        limit=body.limit,
                    )
                except EmbeddingError:
                    log.warning("brain_api_embedding_failed", route="/v1/search")
                    raise _EmbeddingUnavailable from None
            sp.set(result_count=len(hits))
        done("/v1/search", body.user_id, started, query_len=len(body.query), result_count=len(hits))
        return SearchResponse(results=hits)

    @app.post("/v1/citations/verify")
    async def verify(body: VerifyRequest) -> VerifyResponse:
        started = time.perf_counter()
        allowed: set[UUID] = set()
        async with (
            recorder.span("brain.verify", user_id=body.user_id, side="server") as sp,
            request_context(body.user_id) as (session, ctx),
        ):
            if not ctx.is_empty and body.chunk_ids:
                allowed = await verify_citations(session, ctx, body.chunk_ids)
            sp.set(result_count=len(allowed))
        done(
            "/v1/citations/verify",
            body.user_id,
            started,
            query_len=0,
            result_count=len(allowed),
        )
        return VerifyResponse(allowed=sorted(allowed, key=str))

    @app.post("/v1/graph/neighbors")
    async def neighbors(body: NeighborsRequest) -> GraphResult:
        started = time.perf_counter()
        result = GraphResult(entities=[], relations=[])
        async with request_context(body.user_id) as (session, ctx):
            if not ctx.is_empty:
                result = await graph_neighbors(session, ctx, body.entity, limit=body.limit)
        done(
            "/v1/graph/neighbors",
            body.user_id,
            started,
            query_len=len(body.entity),
            result_count=len(result.entities) + len(result.relations),
        )
        return result

    async def embedding_unavailable(_: Request, __: Exception) -> Response:
        return JSONResponse(status_code=503, content={"detail": "embedding unavailable"})

    app.add_exception_handler(_EmbeddingUnavailable, embedding_unavailable)
    return app


class _EmbeddingUnavailable(Exception):
    pass


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Build ``brain_api.main:app`` on first access so importing the module is cheap."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
