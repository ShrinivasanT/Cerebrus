"""Fixtures for the agent end-to-end suite (integration; skips without the TEST_* variables)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio

from .support import Rig, Stack, build_stack


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def stack() -> AsyncIterator[Stack]:
    built = await build_stack()
    try:
        yield built
    finally:
        await built.close()


@pytest_asyncio.fixture(loop_scope="session")
async def rig(stack: Stack) -> AsyncIterator[Rig]:
    r = Rig(stack)
    try:
        yield r
    finally:
        await r.cleanup()
