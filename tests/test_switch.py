"""Tests for the Tibber Grid Reward switch platform."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.coordinator import TibberBlockData
from custom_components.tibber_grid_reward.switch import (
    BatterySmartControlSwitch,
    SmartChargingSwitch,
    async_setup_entry,
)


@pytest.fixture
def mock_api():
    api = MagicMock()
    api.home_id = None
    api.set_smart_charging_enabled = AsyncMock()
    return api


@pytest.fixture
def device():
    return {"id": "vehicle1", "type": "vehicle", "name": "My Car"}


@pytest.fixture
def switch_entity(mock_api, device):
    switch = SmartChargingSwitch(mock_api, "test_entry_id", device, "test_home_id")
    switch.hass = MagicMock()
    switch.async_write_ha_state = MagicMock()
    return switch


def test_switch_initial_state(switch_entity):
    assert switch_entity.name == "My Car Smart Charging"
    assert switch_entity.unique_id == "vehicle1_smart_charging_switch"
    assert switch_entity.is_on is None
    assert switch_entity.icon == "mdi:ev-station"


def test_switch_device_info(switch_entity):
    assert switch_entity.device_info == {
        "identifiers": {(DOMAIN, "vehicle1")},
        "name": "My Car",
        "manufacturer": "Tibber",
    }


def test_update_data_from_grid_reward(switch_entity):
    switch_entity.update_data(
        {
            "flexDevices": [
                {
                    "vehicleId": "vehicle1",
                    "isSmartChargingEnabled": True,
                }
            ]
        }
    )
    assert switch_entity.is_on is True
    switch_entity.async_write_ha_state.assert_called_once()


def test_update_data_from_user_settings(switch_entity):
    switch_entity.update_data(
        {
            "userSettings": [
                {
                    "key": "online.vehicle.smartCharging.enabled",
                    "value": "false",
                }
            ]
        }
    )
    assert switch_entity.is_on is False
    switch_entity.async_write_ha_state.assert_called_once()


def test_update_data_from_smart_charging_status(switch_entity):
    switch_entity.update_data({"smartChargingStatus": "enabled"})
    assert switch_entity.is_on is True
    switch_entity.async_write_ha_state.assert_called_once()

    switch_entity.async_write_ha_state.reset_mock()
    switch_entity.update_data({"smartChargingStatus": "suspended"})
    assert switch_entity.is_on is True
    switch_entity.async_write_ha_state.assert_called_once()


async def test_async_turn_on(switch_entity, mock_api):
    await switch_entity.async_turn_on()
    mock_api.set_smart_charging_enabled.assert_called_once_with(
        home_id="test_home_id",
        vehicle_id="vehicle1",
        enabled=True,
    )
    assert switch_entity.is_on is True
    switch_entity.async_write_ha_state.assert_called_once()


async def test_async_turn_off(switch_entity, mock_api):
    await switch_entity.async_turn_off()
    mock_api.set_smart_charging_enabled.assert_called_once_with(
        home_id="test_home_id",
        vehicle_id="vehicle1",
        enabled=False,
    )
    assert switch_entity.is_on is False
    switch_entity.async_write_ha_state.assert_called_once()


async def test_async_setup_entry(mock_api, device):
    hass = MagicMock()
    config_entry = MagicMock()
    config_entry.entry_id = "test_entry"
    config_entry.data = {"home_id": "test_home_id"}

    hass.data = {
        DOMAIN: {
            "test_entry": {
                "api": mock_api,
                "flex_devices": [
                    device,
                    {"id": "battery1", "type": "battery", "name": "Battery"},
                ],
                "grid_reward_devices": [],
                "vehicle_devices": {"vehicle1": []},
            }
        }
    }

    async_add_entities = MagicMock()
    coordinator = MagicMock()
    coordinator.data = TibberBlockData({"operation_mode": {"current": "BASIC"}})
    with patch(
        "custom_components.tibber_grid_reward.switch.get_or_create_battery_coordinator",
        return_value=coordinator,
    ):
        await async_setup_entry(hass, config_entry, async_add_entities)

    async_add_entities.assert_called_once()
    entities = async_add_entities.call_args[0][0]
    assert len(entities) == 2
    assert isinstance(entities[0], SmartChargingSwitch)
    assert isinstance(entities[1], BatterySmartControlSwitch)
    assert entities[0] in hass.data[DOMAIN]["test_entry"]["grid_reward_devices"]
    assert entities[0] in hass.data[DOMAIN]["test_entry"]["vehicle_devices"]["vehicle1"]


@pytest.mark.parametrize(
    "data",
    [
        {"flexDevices": [{"vehicleId": "v1", "isSmartChargingEnabled": True}]},
        {
            "userSettings": [
                {"key": "online.vehicle.smartCharging.isEnabled", "value": True}
            ]
        },
        {"smartChargingStatus": "enabled"},
    ],
)
def test_update_data_on_disabled_switch_does_not_raise(data):
    """A disabled entity has no hass, but must not break the update loop."""
    switch = SmartChargingSwitch(MagicMock(), "entry", {"id": "v1"}, "home")

    switch.update_data(data)

    assert switch.is_on is True


@pytest.fixture
def battery_device():
    return {"id": "battery1", "type": "battery", "name": "Batty"}


def _battery_switch(mode: str | None, api=None):
    """Build a battery switch whose coordinator reports the given mode."""
    coordinator = MagicMock()
    coordinator.data = (
        TibberBlockData({"operation_mode": {"current": mode}})
        if mode is not None
        else TibberBlockData({})
    )
    coordinator.async_request_refresh = AsyncMock()
    switch = BatterySmartControlSwitch(
        api or MagicMock(),
        coordinator,
        "test_entry_id",
        {"id": "battery1", "type": "battery", "name": "Batty"},
        "test_home_id",
    )
    switch.async_write_ha_state = MagicMock()
    return switch


def test_battery_switch_initial_state():
    switch = _battery_switch("SMART_EARNINGS")
    assert switch.name == "Batty Smart Control"
    assert switch.unique_id == "battery1_smart_control_switch"
    assert switch.icon == "mdi:home-battery"
    assert switch.is_on is True


def test_battery_switch_device_info():
    switch = _battery_switch("BASIC")
    assert switch.device_info == {
        "identifiers": {(DOMAIN, "battery1")},
        "name": "Batty",
        "manufacturer": "Tibber",
    }


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("SMART_EARNINGS", True), ("BASIC", False), (None, None)],
)
def test_battery_switch_reflects_operation_mode(mode, expected):
    assert _battery_switch(mode).is_on is expected


def test_battery_switch_unknown_without_data():
    switch = _battery_switch("BASIC")
    switch.coordinator.data = None
    assert switch.is_on is None


async def test_battery_switch_turn_on():
    api = MagicMock()
    api.set_battery_smart_control = AsyncMock(return_value="SMART_EARNINGS")
    switch = _battery_switch("BASIC", api)

    await switch.async_turn_on()

    api.set_battery_smart_control.assert_awaited_once_with(
        home_id="test_home_id", battery_id="battery1", enabled=True
    )
    assert switch.is_on is True
    switch.coordinator.async_request_refresh.assert_awaited_once()


async def test_battery_switch_turn_off():
    api = MagicMock()
    api.set_battery_smart_control = AsyncMock(return_value="BASIC")
    switch = _battery_switch("SMART_EARNINGS", api)

    await switch.async_turn_off()

    api.set_battery_smart_control.assert_awaited_once_with(
        home_id="test_home_id", battery_id="battery1", enabled=False
    )
    assert switch.is_on is False


async def test_battery_switch_falls_back_when_mutation_returns_nothing():
    """A mutation that answers without a mode still flips the toggle."""
    api = MagicMock()
    api.set_battery_smart_control = AsyncMock(return_value=None)
    switch = _battery_switch("BASIC", api)

    await switch.async_turn_on()

    assert switch.is_on is True


async def test_battery_switch_poll_supersedes_mutation_result():
    """A later poll wins over the value adopted from the mutation."""
    api = MagicMock()
    api.set_battery_smart_control = AsyncMock(return_value="SMART_EARNINGS")
    switch = _battery_switch("BASIC", api)
    await switch.async_turn_on()
    assert switch.is_on is True

    switch.coordinator.data = TibberBlockData({"operation_mode": {"current": "BASIC"}})
    switch._handle_coordinator_update()

    assert switch.is_on is False
