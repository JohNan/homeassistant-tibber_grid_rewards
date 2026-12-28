"""Tests for RewardSessionTracker and callback fault isolation."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tibber_grid_reward import async_setup_entry
from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.daily_tracker import DailyRewardTracker
from custom_components.tibber_grid_reward.session_tracker import RewardSessionTracker


@pytest.fixture
def mock_hass():
    """Fixture for a mock Home Assistant instance."""
    hass = MagicMock()
    hass.async_create_task.side_effect = lambda coro: asyncio.create_task(coro)
    return hass


@pytest.fixture
@patch("custom_components.tibber_grid_reward.session_tracker.Store")
def tracker(mock_store_cls, mock_hass):
    """Fixture for a RewardSessionTracker instance."""
    mock_store = mock_store_cls.return_value
    mock_store.async_load = AsyncMock(return_value=None)
    mock_store.async_save = AsyncMock()

    tracker_instance = RewardSessionTracker(mock_hass)
    tracker_instance._store = mock_store
    return tracker_instance


async def test_normal_session_lifecycle(tracker):
    """Test starting, updating, and ending a normal reward session."""
    start = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
    end = start + timedelta(minutes=30)

    with patch(
        "custom_components.tibber_grid_reward.session_tracker.dt_util.utcnow",
        side_effect=[start, end],
    ):
        assert tracker.last_session is None
        tracker.update_state("GridRewardDelivering", 10.0)
        await asyncio.sleep(0)
        assert tracker.current_session_reward == 0.0
        assert tracker._store.async_save.await_count == 1

        tracker.update_state("GridRewardDelivering", 10.04)
        await asyncio.sleep(0)
        assert tracker.current_session_reward == 0.04
        assert tracker._store.async_save.await_count == 1

        tracker.update_state("GridRewardAvailable", 10.12)
        await asyncio.sleep(0)

    assert tracker.current_session_reward == 0.0
    assert tracker.last_session == {
        "start_time": start.isoformat(),
        "end_time": end.isoformat(),
        "duration_minutes": 30.0,
        "reward": 0.12,
    }
    assert tracker._store.async_save.await_count == 2


async def test_session_across_midnight_same_month(tracker, mock_hass):
    """A session crossing midnight stays positive even when daily_reward resets."""
    with patch("custom_components.tibber_grid_reward.daily_tracker.Store") as store_cls:
        daily_store = store_cls.return_value
        daily_store.async_load = AsyncMock(return_value={})
        daily_store.async_save = AsyncMock()
        daily_tracker = DailyRewardTracker(mock_hass)
        daily_tracker._store = daily_store

    daily_tracker._data["reward_at_start_of_day"] = 10.0
    daily_tracker.update_monthly_reward(10.32)
    tracker.update_state("GridRewardDelivering", 10.32)
    await asyncio.sleep(0)
    assert daily_tracker.daily_reward == pytest.approx(0.32)
    assert tracker.current_session_reward == 0.0

    # Midnight resets daily_reward to 0.0 while rewardCurrentMonth keeps increasing
    daily_tracker._reset_daily_reward()
    await asyncio.sleep(0)
    assert daily_tracker.daily_reward == 0.0

    daily_tracker.update_monthly_reward(10.38)
    tracker.update_state("GridRewardAvailable", 10.38)
    await asyncio.sleep(0)

    assert tracker.last_session["reward"] == 0.06


async def test_session_across_month_rollover(tracker):
    """Month rollover mid-session preserves pre-rollover earnings and persists state."""
    tracker.update_state("GridRewardDelivering", 100.00)
    await asyncio.sleep(0)
    assert tracker._store.async_save.await_count == 1

    tracker.update_state("GridRewardDelivering", 100.04)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.04
    assert tracker._store.async_save.await_count == 1

    # Rollover: monthly reward drops from 100.04 to 0.02
    tracker.update_state("GridRewardDelivering", 0.02)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.06
    assert tracker._store.async_save.await_count == 2

    tracker.update_state("GridRewardAvailable", 0.05)
    await asyncio.sleep(0)
    assert tracker.last_session["reward"] == 0.09
    assert tracker._store.async_save.await_count == 3


async def test_none_monthly_reward_handling(tracker):
    """Handle None rewardCurrentMonth at start, mid-session, and end."""
    tracker.update_state("GridRewardDelivering", None)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.0
    assert tracker._store.async_save.await_count == 1

    # First non-None value anchors without counting the entire monthly balance
    tracker.update_state("GridRewardDelivering", 25.0)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.0
    assert tracker._store.async_save.await_count == 2

    tracker.update_state("GridRewardDelivering", 25.07)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.07

    # Missing reward mid-session leaves accumulated value unchanged
    tracker.update_state("GridRewardDelivering", None)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.07

    # Ending session with None preserves previously accumulated reward
    tracker.update_state("GridRewardAvailable", None)
    await asyncio.sleep(0)
    assert tracker.last_session["reward"] == 0.07


async def test_zero_monthly_reward_start_and_increment(tracker):
    """A 0.0 starting monthly reward is treated as a valid baseline, not missing."""
    tracker.update_state("GridRewardDelivering", 0.0)
    await asyncio.sleep(0)
    assert tracker._data["active_session"]["last_reward"] == 0.0
    assert tracker._store.async_save.await_count == 1

    tracker.update_state("GridRewardAvailable", 0.15)
    await asyncio.sleep(0)
    assert tracker.last_session["reward"] == 0.15


async def test_restart_mid_session_preserves_accumulated_reward(tracker):
    """After restart before any WS update, current_session_reward is never negative."""
    tracker._store.async_load = AsyncMock(
        return_value={
            "active_session": {
                "start_time": "2026-12-26T23:59:00+00:00",
                "last_reward": 10.05,
                "accumulated_reward": 0.05,
            },
            "completed_sessions": [],
        }
    )

    await tracker.async_load()
    assert tracker.current_session_reward == 0.05

    tracker.update_state("GridRewardDelivering", 10.08)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.08

    tracker.update_state("GridRewardAvailable", 10.10)
    await asyncio.sleep(0)
    assert tracker.last_session["reward"] == 0.10


async def test_legacy_storage_active_session_migration(tracker):
    """Legacy active_session with only reward_at_start anchors cleanly to monthly counter."""
    tracker._store.async_load = AsyncMock(
        return_value={
            "active_session": {
                "start_time": "2026-12-26T23:59:00+00:00",
                "reward_at_start": 0.32,
            },
            "completed_sessions": [],
        }
    )

    await tracker.async_load()
    assert tracker.current_session_reward == 0.0

    # Anchors to monthly value without negative spike or attributing full monthly total
    tracker.update_state("GridRewardDelivering", 10.32)
    await asyncio.sleep(0)
    assert tracker.current_session_reward == 0.0
    assert tracker._data["active_session"]["last_reward"] == 10.32
    assert tracker._store.async_save.await_count == 1

    tracker.update_state("GridRewardAvailable", 10.38)
    await asyncio.sleep(0)
    assert tracker.last_session["reward"] == 0.06


async def test_init_callbacks_isolate_errors_and_use_monthly_reward(
    hass: HomeAssistant,
):
    """Verify __init__ callbacks pass rewardCurrentMonth and isolate entity exceptions."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="entry_h1",
        data={
            "username": "user@test.com",
            "password": "secret_password",
            "home_id": "h1",
            "flex_devices": [{"id": "v1", "type": "vehicle"}],
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.tibber_grid_reward.TibberAPI.get_homes",
            AsyncMock(return_value=[{"id": "h1"}]),
        ),
        patch(
            "custom_components.tibber_grid_reward.daily_tracker.Store"
        ) as daily_store_cls,
        patch(
            "custom_components.tibber_grid_reward.daily_tracker.async_track_time_change"
        ),
        patch(
            "custom_components.tibber_grid_reward.session_tracker.Store"
        ) as session_store_cls,
        patch(
            "custom_components.tibber_grid_reward.TibberAPI.run_multiplexed_subscription",
            AsyncMock(),
        ),
        patch(
            "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
            AsyncMock(),
        ),
    ):
        daily_store = daily_store_cls.return_value
        daily_store.async_load = AsyncMock(return_value={})
        daily_store.async_save = AsyncMock()
        session_store = session_store_cls.return_value
        session_store.async_load = AsyncMock(return_value=None)
        session_store.async_save = AsyncMock()

        assert await async_setup_entry(hass, entry) is True

        hub = hass.data[f"{DOMAIN}_accounts"]["user@test.com"]
        grid_cb = hub._home_callbacks[entry.entry_id]
        vehicle_cb = hub._vehicle_callbacks[entry.entry_id]["v1"]

        entry_data = hass.data[DOMAIN][entry.entry_id]
        daily_tracker = entry_data["daily_tracker"]
        session_tracker = entry_data["session_tracker"]

        failing_grid = MagicMock()
        failing_grid.unique_id = "failing_grid"
        failing_grid.update_data.side_effect = RuntimeError("Attribute hass is None")
        healthy_grid = MagicMock()
        healthy_grid.unique_id = "healthy_grid"
        entry_data["grid_reward_devices"].extend([failing_grid, healthy_grid])

        coordinator = MagicMock()
        coordinator.async_request_refresh = AsyncMock()
        entry_data["battery_coordinators"]["bat1"] = coordinator

        failing_vehicle = MagicMock()
        failing_vehicle.unique_id = "failing_vehicle"
        failing_vehicle.update_data.side_effect = RuntimeError("Attribute hass is None")
        healthy_vehicle = MagicMock()
        healthy_vehicle.unique_id = "healthy_vehicle"
        entry_data["vehicle_devices"]["v1"].extend([failing_vehicle, healthy_vehicle])

        # Trigger start before midnight, reset daily tracker, trigger end after midnight
        daily_tracker._data["reward_at_start_of_day"] = 10.0
        start_payload = {
            "state": {"__typename": "GridRewardDelivering"},
            "rewardCurrentMonth": 10.32,
        }
        grid_cb(start_payload)
        daily_tracker._reset_daily_reward()
        end_payload = {
            "state": {"__typename": "GridRewardAvailable"},
            "rewardCurrentMonth": 10.38,
        }
        grid_cb(end_payload)
        vehicle_cb({"smartChargingStatus": "enabled"})

        await hass.async_block_till_done()

        assert session_tracker.last_session["reward"] == 0.06
        assert healthy_grid.update_data.call_count == 2
        assert coordinator.async_request_refresh.await_count == 2
        healthy_vehicle.update_data.assert_called_once_with(
            {"smartChargingStatus": "enabled"}
        )
