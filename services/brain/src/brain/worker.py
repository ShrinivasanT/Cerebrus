"""The ingestion worker: consumes ``ingestion_jobs`` and serves health on :8001.

Run with ``python -m brain.worker``. SIGTERM stops taking new messages, lets in-flight jobs
finish (bounded), then closes connections.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

from brain.health import build_health_app, make_health_server, readiness_checks
from brain.jobs import make_handler
from brain.runtime import Runtime, build_runtime
from brain.settings import BrainSettings, load_brain_settings
from cb_common.jobs import INGESTION_QUEUE
from cb_common.logging import configure_logging, get_logger
from cb_common.queue import Handler, MessageEnvelope

SERVICE = "brain-worker"
SHUTDOWN_GRACE_SECONDS = 30.0

log = get_logger(__name__)


class InflightTracker:
    """Wraps a handler to know which messages are still being processed."""

    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self._inflight = 0
        self._idle = asyncio.Event()
        self._idle.set()

    async def __call__(self, envelope: MessageEnvelope) -> None:
        self._inflight += 1
        self._idle.clear()
        try:
            await self._handler(envelope)
        finally:
            self._inflight -= 1
            if self._inflight == 0:
                self._idle.set()

    async def wait_idle(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._idle.wait(), seconds)
        except TimeoutError:
            return False
        return True


def install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # e.g. Windows
            loop.add_signal_handler(sig, stop.set)


async def run(settings: BrainSettings, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    runtime: Runtime = await build_runtime(settings, service=SERVICE)
    await runtime.start_config()
    tracker = InflightTracker(make_handler(runtime.ctx))
    health = make_health_server(build_health_app(readiness_checks(settings, runtime.engine)))
    health_task = asyncio.create_task(health.serve(), name="health")
    try:
        consumer_tag = await runtime.queue.consume(INGESTION_QUEUE, tracker)
        log.info("worker_started", queue=INGESTION_QUEUE)
        await stop.wait()
        log.info("worker_stopping")
        # Stop deliveries first, then let running jobs finish; unacked ones are redelivered.
        await runtime.queue.cancel(INGESTION_QUEUE, consumer_tag)
        if not await tracker.wait_idle(SHUTDOWN_GRACE_SECONDS):
            log.warning("worker_shutdown_timeout")
    finally:
        health.should_exit = True
        await asyncio.gather(health_task, return_exceptions=True)
        await runtime.aclose()
    log.info("worker_stopped")


def main() -> None:
    settings = load_brain_settings()
    configure_logging(SERVICE, settings.log_level)

    async def runner() -> None:
        stop = asyncio.Event()
        install_stop_handlers(stop)
        await run(settings, stop)

    asyncio.run(runner())


if __name__ == "__main__":
    main()
