"""pytest fixtures."""

from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""
    yield


@pytest.fixture(autouse=True)
def battery_first_refresh():
    """Stub the battery coordinators' first refresh in async_setup_entry.

    The tests call async_setup_entry directly, with the entry still
    NOT_LOADED, where HA refuses async_config_entry_first_refresh. Tests that
    care about the first refresh assert on this mock.
    """
    with patch(
        "custom_components.tibber_grid_reward.coordinator."
        "TibberQueryDataCoordinator.async_config_entry_first_refresh",
        new_callable=AsyncMock,
    ) as first_refresh:
        yield first_refresh
