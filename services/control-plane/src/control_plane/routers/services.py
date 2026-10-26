"""Admin view of each polling service: applied config revision and health (track CB)."""

import asyncio
from collections.abc import Mapping
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from cb_common import config_keys
from cb_common.models import ServiceStatus
from control_plane import config_service
from control_plane.deps import SessionDep, require_admin
from control_plane.schemas.services import ServiceOut, ServiceState

router = APIRouter(
    prefix="/admin/services", tags=["admin: services"], dependencies=[Depends(require_admin)]
)

PROBE_TIMEOUT_SECONDS = 2.0
BRAIN_API = "brain-api"
# None = not probed (the brain worker and scheduler have no HTTP port).
DEFAULT_HEALTH_URLS: dict[str, str | None] = {
    config_keys.LLM_GATEWAY: "http://llm-gateway:4000/health/liveliness",
    config_keys.CHANNEL_GATEWAY: "http://channel-gateway:8003/healthz",
    config_keys.EVENT_RECEIVER: "http://event-receiver:8080/healthz",
    config_keys.AGENT: "http://agent:8004/healthz",
    config_keys.BRAIN: None,
    BRAIN_API: "http://brain-api:8002/healthz",
}


def get_health_urls(request: Request) -> Mapping[str, str | None]:
    """The URL map; tests set ``app.state.service_health_urls`` to point at fakes."""
    urls: Mapping[str, str | None] = getattr(
        request.app.state, "service_health_urls", DEFAULT_HEALTH_URLS
    )
    return urls


def get_health_transport(request: Request) -> httpx.AsyncBaseTransport | None:
    """Optional transport for the probes (``app.state.service_health_transport``, for tests)."""
    transport: httpx.AsyncBaseTransport | None = getattr(
        request.app.state, "service_health_transport", None
    )
    return transport


async def probe_health(
    urls: Mapping[str, str | None],
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
) -> dict[str, bool | None]:
    """GET every URL concurrently. True for a 2xx answer, False for anything else (including
    timeouts and refused connections), None for a service without a URL."""
    async with httpx.AsyncClient(timeout=timeout_seconds, transport=transport) as client:

        async def one(url: str | None) -> bool | None:
            if url is None:
                return None
            try:
                return (await client.get(url)).is_success
            except httpx.HTTPError:
                return False

        names = list(urls)
        results = await asyncio.gather(*(one(urls[n]) for n in names))
    return dict(zip(names, results, strict=True))


def _state(row: ServiceStatus | None, current: int) -> ServiceState:
    if row is None:
        return "never"
    if row.revision < current:
        return "pending"
    return "applied" if row.ok else "error"


@router.get("")
async def list_services(
    session: SessionDep,
    urls: Annotated[Mapping[str, str | None], Depends(get_health_urls)],
    transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_health_transport)],
) -> list[ServiceOut]:
    current = await config_service.get_revision(session)
    rows = {r.service: r for r in await session.scalars(select(ServiceStatus))}
    health = await probe_health(urls, transport)
    out: list[ServiceOut] = []
    for service in config_keys.SERVICES:
        row = rows.get(service)
        out.append(
            ServiceOut(
                service=service,
                current_revision=current,
                applied_revision=row.revision if row else None,
                ok=row.ok if row else None,
                error_code=row.error_code if row else None,
                reported_at=row.reported_at if row else None,
                state=_state(row, current),
                healthy=health.get(service),
                polls=True,
            )
        )
    # Health only: brain-api reads no dashboard settings; the control plane reads its own DB.
    out.append(
        ServiceOut(
            service=BRAIN_API,
            current_revision=current,
            applied_revision=None,
            ok=None,
            error_code=None,
            reported_at=None,
            state="never",
            healthy=health.get(BRAIN_API),
            polls=False,
        )
    )
    out.append(
        ServiceOut(
            service=config_keys.CONTROL_PLANE,
            current_revision=current,
            applied_revision=current,
            ok=True,
            error_code=None,
            reported_at=None,
            state="applied",
            healthy=True,
            polls=False,
        )
    )
    return out
