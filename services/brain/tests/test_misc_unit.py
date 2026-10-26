"""Small pure pieces: source config parsing, search helpers, in-flight tracking, health app."""

import asyncio
import uuid

import httpx

from brain.health import build_health_app
from brain.pipeline import SourceInfo
from brain.search import vector_literal
from brain.worker import InflightTracker
from cb_common.queue import MessageEnvelope


def source(config: dict[str, object]) -> SourceInfo:
    return SourceInfo(id=uuid.uuid4(), type="fake", name="s", config=config)


def test_source_info_rules_and_default() -> None:
    info = source(
        {
            "default_level": "internal",
            "folder_rules": [
                {"folder_id": "fld_hr", "level": "confidential"},
                {"folder_id": "fld_payroll", "level": "restricted"},
                {"folder_id": "", "level": "x"},
                "garbage",
            ],
        }
    )
    assert info.default_level == "internal"
    assert info.folder_rules == {"fld_hr": "confidential", "fld_payroll": "restricted"}


def test_source_info_defaults_when_config_is_empty() -> None:
    info = source({})
    assert info.default_level == "internal"
    assert info.folder_rules == {}


def test_vector_literal_is_pgvector_text() -> None:
    assert vector_literal([1.0, 0.5, -0.25]) == "[1,0.5,-0.25]"


async def test_inflight_tracker_reports_idle_after_work() -> None:
    gate = asyncio.Event()

    async def slow(_: MessageEnvelope) -> None:
        await gate.wait()

    tracker = InflightTracker(slow)
    env = MessageEnvelope.new("x", {})
    task = asyncio.create_task(tracker(env))
    await asyncio.sleep(0)
    assert not await tracker.wait_idle(0.05)
    gate.set()
    await task
    assert await tracker.wait_idle(0.05)


async def test_health_app_reports_readiness() -> None:
    async def ok() -> None:
        return None

    async def broken() -> None:
        raise ConnectionError("down")

    for checks, status in (({"db": ok}, 200), ({"db": ok, "minio": broken}, 503)):
        app = build_health_app(checks)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            assert (await client.get("/healthz")).status_code == 200
            ready = await client.get("/readyz")
        assert ready.status_code == status
