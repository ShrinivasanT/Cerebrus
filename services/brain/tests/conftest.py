"""Fixtures for the brain integration tests (they skip without TEST_* env vars)."""

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from brain_harness import Harness, build_drive_harness, build_harness, env_urls

from cb_connectors import registry
from cb_connectors.fake import FakeConnector

# The pipeline resolves connectors by source.type; tests use the `fake` type with a connector
# instance they control (see brain_harness.build_harness).
if "fake" not in registry.available():
    registry.register(FakeConnector)


def _require_env() -> None:
    if env_urls() is None:
        pytest.skip("TEST_BRAIN_DATABASE_URL / TEST_RABBITMQ_URL not set")


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    _require_env()
    h = await build_harness()
    try:
        yield h
    finally:
        await h.close()


@pytest.fixture
async def drive_harness() -> AsyncIterator[Harness]:
    _require_env()
    h = await build_drive_harness()
    try:
        yield h
    finally:
        await h.close()
