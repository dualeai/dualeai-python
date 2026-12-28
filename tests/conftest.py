"""The fixtures of the whole suite."""

from collections.abc import AsyncIterator

import pytest

from tests.support.platform import Platform, running_platform


@pytest.fixture
async def platform() -> AsyncIterator[Platform]:
    """A platform of its own for each test."""
    async with running_platform() as one:
        yield one
