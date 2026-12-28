from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.tibber_grid_reward.client import TibberConnectionError
from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.coordinator import (
    TibberBatteryData,
    TibberBatteryDataCoordinator,
)
from custom_components.tibber_grid_reward.sensor import (
    BATTERY_ACTIVITY_SENSOR_DESCRIPTION,
    BATTERY_PLANNED_SENSOR_DESCRIPTION,
    BATTERY_SAVINGS_SENSORS,
    BATTERY_VALUE_ITEM_SENSORS,
    FLEX_DEVICE_SENSORS,
    GRID_REWARD_SENSORS,
    PRICE_SENSOR_DESCRIPTION,
    BatteryActivitySensor,
    BatteryPlannedActivitySensor,
    BatterySavingsSensor,
    BatteryValueItemSensor,
    FlexDeviceSensor,
    GridRewardCurrentDaySensor,
    GridRewardSensor,
    GridRewardsHistorySensor,
    PriceSensor,
    RewardSessionSensor,
    VehicleBatterySensor,
    VehicleGridRewardSensor,
    _VehicleBatterySensorManager,
    async_setup_entry,
)


@pytest.fixture
def mock_api():
    """Fixture for a mock Tibber API."""
    return MagicMock()


@pytest.fixture
def entry_id():
    """Fixture for a config entry ID."""
    return "test_entry_id"


@pytest.mark.parametrize(
    "description",
    GRID_REWARD_SENSORS,
)
async def test_grid_reward_sensors(mock_api, entry_id, description):
    """Test the GridRewardSensor."""
    sensor = GridRewardSensor(mock_api, entry_id, description)
    sensor.hass = MagicMock()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.name == description.name
    assert sensor.unique_id == f"{entry_id}_{description.key}"

    # Test update_data and state logic
    data = {
        "state": {
            "__typename": "GridRewardDelivering",
            "reasons": ["reason1", "reason2"],
            "reason": "delivering",
        },
        "rewardCurrentMonth": 100,
        "rewardCurrency": "EUR",
    }
    sensor.update_data(data)

    state = sensor._get_state(data)
    if description.key == "grid_reward_state":
        assert state == "GridRewardDelivering"
    elif description.key == "grid_reward_reason":
        assert state == "reason1, reason2"
    elif description.key == "grid_reward_current_month":
        assert state == 100
        assert sensor.native_unit_of_measurement == "EUR"

    sensor.async_write_ha_state.assert_called_once()


async def test_grid_reward_current_day_sensor(mock_api, entry_id):
    """Test the GridRewardCurrentDaySensor."""
    mock_tracker = MagicMock()
    mock_tracker.daily_reward = 10.5
    description = next(
        d for d in GRID_REWARD_SENSORS if d.key == "grid_reward_current_day"
    )
    sensor = GridRewardCurrentDaySensor(mock_api, entry_id, mock_tracker, description)
    sensor.hass = MagicMock()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.name == "Grid Reward Current Day"
    assert sensor.unique_id == f"{entry_id}_grid_reward_current_day"

    data = {"rewardCurrency": "EUR"}
    sensor.update_data(data)
    state = sensor._get_state(data)
    assert state == 10.5
    assert sensor.native_unit_of_measurement == "EUR"
    sensor.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize(
    "description",
    [
        d
        for d in GRID_REWARD_SENSORS
        if d.key in ("last_reward_session", "current_reward_session")
    ],
)
async def test_reward_session_sensor(mock_api, entry_id, description):
    """Test the RewardSessionSensor."""
    mock_session_tracker = MagicMock()
    mock_session_tracker.last_session = {
        "start_time": "2023-01-01T12:00:00+00:00",
        "end_time": "2023-01-01T13:00:00+00:00",
        "duration_minutes": 60,
        "reward": 1.23,
    }
    mock_session_tracker.current_session_reward = 0.5
    sensor = RewardSessionSensor(mock_api, entry_id, mock_session_tracker, description)
    sensor.hass = MagicMock()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.name == description.name
    assert sensor.unique_id == f"{entry_id}_{description.key}"

    data = {"rewardCurrency": "EUR"}
    sensor.update_data(data)
    state = sensor._get_state(data)

    if description.key == "last_reward_session":
        assert state == dt_util.parse_datetime("2023-01-01T13:00:00+00:00")
        assert sensor.extra_state_attributes["reward"] == 1.23
    elif description.key == "current_reward_session":
        assert state == 0.5
        assert sensor.native_unit_of_measurement == "EUR"

    sensor.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize("description", FLEX_DEVICE_SENSORS)
async def test_flex_device_sensor(mock_api, entry_id, description):
    """Test the FlexDeviceSensor."""
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    sensor = FlexDeviceSensor(mock_api, entry_id, device, description)
    sensor.hass = MagicMock()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.name == f"My Car {description.name}"
    assert sensor.unique_id == f"vehicle1_{description.key}"

    data = {
        "flexDevices": [
            {
                "vehicleId": "vehicle1",
                "state": {"__typename": "PluggedIn"},
                "isPluggedIn": True,
            }
        ]
    }
    sensor.update_data(data)

    device_data = data["flexDevices"][0]
    state = sensor._get_state(device_data)

    if description.key == "state":
        assert state == "PluggedIn"
    elif description.key == "grid_reward_reason":
        assert state is None
    elif description.key == "connectivity":
        assert state == "Plugged In"
        assert sensor.icon == "mdi:car-electric"

    sensor.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize("description", FLEX_DEVICE_SENSORS, ids=lambda d: d.key)
@pytest.mark.parametrize(
    "device_type, device_id_key, delivering_connectivity, available_connectivity",
    [
        ("vehicle", "vehicleId", "Plugged In", "Unplugged"),
        ("battery", "batteryId", "Online", "Online"),
    ],
    ids=["vehicle", "battery"],
)
@pytest.mark.parametrize(
    "missing_snapshot",
    [
        pytest.param(
            {
                "flexDevices": [
                    {
                        "vehicleId": "other-vehicle",
                        "state": {"__typename": "GridRewardDelivering"},
                        "isPluggedIn": True,
                    },
                    {
                        "batteryId": "other-battery",
                        "state": {"__typename": "GridRewardDelivering"},
                    },
                ]
            },
            id="other-devices",
        ),
        pytest.param({"flexDevices": []}, id="empty-list"),
        pytest.param({}, id="missing-key"),
        pytest.param({"flexDevices": None}, id="null-list"),
    ],
)
async def test_flex_device_sensor_missing_snapshot_clears_state_and_recovers(
    mock_api,
    entry_id,
    description,
    device_type,
    device_id_key,
    delivering_connectivity,
    available_connectivity,
    missing_snapshot,
):
    """A missing device loses stale status and recovers on the same entity."""
    device = {"id": "flex-device", "type": device_type, "name": "Tribe1"}
    sensor = FlexDeviceSensor(mock_api, entry_id, device, description)
    expected_values = {
        "state": ("GridRewardDelivering", "GridRewardAvailable"),
        "grid_reward_reason": ("excess", "SmartCharging"),
        "connectivity": (delivering_connectivity, available_connectivity),
    }
    delivering_value, available_value = expected_values[description.key]
    expected_device_info = {
        "identifiers": {(DOMAIN, "flex-device")},
        "name": "Tribe1",
        "manufacturer": "Tibber",
    }
    expected_unique_id = f"flex-device_{description.key}"

    sensor.update_data(
        {
            "flexDevices": [
                {
                    device_id_key: "flex-device",
                    "state": {
                        "__typename": "GridRewardDelivering",
                        "reason": "excess",
                    },
                    "isPluggedIn": True,
                }
            ]
        }
    )
    assert sensor.native_value == delivering_value
    assert sensor.extra_state_attributes == (
        {"state": "GridRewardDelivering", "reason": "excess"}
        if description.key in ("state", "grid_reward_reason")
        else {}
    )

    sensor.update_data(missing_snapshot)

    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}
    assert sensor.unique_id == expected_unique_id
    assert sensor.device_info == expected_device_info

    sensor.update_data(
        {
            "flexDevices": [
                {
                    device_id_key: "flex-device",
                    "state": {
                        "__typename": "GridRewardAvailable",
                        "kind": "SmartCharging",
                    },
                    "isPluggedIn": False,
                }
            ]
        }
    )

    assert sensor.native_value == available_value
    assert sensor.extra_state_attributes == (
        {"state": "GridRewardAvailable", "kind": "SmartCharging"}
        if description.key in ("state", "grid_reward_reason")
        else {}
    )
    assert sensor.unique_id == expected_unique_id
    assert sensor.device_info == expected_device_info


@pytest.fixture
def mock_hass():
    """Mock HomeAssistant instance."""
    hass = MagicMock(spec=HomeAssistant)
    hass.data = {DOMAIN: {}}
    return hass


@pytest.fixture
def mock_config_entry():
    """Mock ConfigEntry instance."""
    entry = MagicMock(spec=ConfigEntry)
    entry.entry_id = "test_entry_id"
    entry.data = {
        "home_id": "test_home_id",
        "api_key": "test_api_key",
        "flex_devices": [],
    }
    entry.options = {}
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    return entry


@patch("custom_components.tibber_grid_reward.sensor.TibberPublicAPI")
async def test_price_sensor_isolation(mock_public_api, mock_hass, mock_config_entry):
    """Test that PriceSensor is not added to grid_reward_devices."""
    mock_tibber_api = MagicMock()
    mock_hass.data[DOMAIN][mock_config_entry.entry_id] = {
        "api": mock_tibber_api,
        "public_api": mock_public_api,
        "flex_devices": [],
        "grid_reward_devices": [],
        "daily_tracker": MagicMock(),
        "session_tracker": MagicMock(),
    }

    async_add_entities = MagicMock()

    await async_setup_entry(mock_hass, mock_config_entry, async_add_entities)

    grid_reward_devices = mock_hass.data[DOMAIN][mock_config_entry.entry_id][
        "grid_reward_devices"
    ]

    assert not any(isinstance(device, PriceSensor) for device in grid_reward_devices), (
        "PriceSensor should not be in grid_reward_devices"
    )

    added_entities = async_add_entities.call_args[0][0]
    assert any(isinstance(entity, PriceSensor) for entity in added_entities), (
        "PriceSensor should be added to entities"
    )


@pytest.mark.parametrize(
    ("currency", "expected_unit"),
    [("EUR", "EUR/kWh"), ("SEK", "SEK/kWh"), ("NOK", "NOK/kWh")],
)
async def test_price_sensor_update(currency, expected_unit):
    """Test PriceSensor reports the current electricity price per kWh."""
    mock_public_api = MagicMock()

    now = dt_util.now()
    current_hour = now.replace(minute=0, second=0, microsecond=0)
    # Use a string format similar to what Tibber API returns (e.g., +02:00 or Z)
    # ISO string with explicit timezone to test parsing logic
    current_hour_str = current_hour.strftime("%Y-%m-%dT%H:%M:%S%z")
    if not current_hour_str.endswith("Z") and "+" not in current_hour_str[-6:]:
        # If naive, just format it like Tibber API would return, e.g. .isoformat()
        current_hour_str = current_hour.isoformat()

    # Let's ensure it has an explicit offset to test robust parsing, Home Assistant's dt_util.now() is timezone aware
    # Tibber usually returns like: 2024-04-01T12:00:00.000+02:00
    current_hour_str = current_hour.strftime("%Y-%m-%dT%H:%M:%S.000%z")
    # Python strftime %z produces +0200, Tibber produces +02:00
    if len(current_hour_str) >= 5 and current_hour_str[-5] in ("+", "-"):
        current_hour_str = current_hour_str[:-2] + ":" + current_hour_str[-2:]

    mock_public_api.get_price_info = AsyncMock(
        return_value={
            "today": [
                {
                    "total": 0.5,
                    "energy": 0.4,
                    "tax": 0.1,
                    "startsAt": current_hour_str,
                    "currency": currency,
                }
            ],
            "tomorrow": [],
        }
    )

    sensor = PriceSensor(
        mock_public_api,
        "test_home_id",
        "test_entry_id",
        PRICE_SENSOR_DESCRIPTION,
    )

    await sensor.async_update()

    assert sensor.native_value == 0.5
    assert sensor.native_unit_of_measurement == expected_unit
    assert sensor.device_class is None


def test_sensor_update_data_no_hass(mock_api, entry_id):
    """Test sensor update_data when self.hass is None does not raise RuntimeError."""
    description = GRID_REWARD_SENSORS[0]
    sensor = GridRewardSensor(mock_api, entry_id, description)
    assert sensor.hass is None

    sensor.update_data({"state": {"__typename": "GridRewardDelivering"}})
    assert sensor.native_value == "GridRewardDelivering"

    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    flex_description = FLEX_DEVICE_SENSORS[0]
    flex_sensor = FlexDeviceSensor(mock_api, entry_id, device, flex_description)
    assert flex_sensor.hass is None

    flex_sensor.update_data(
        {
            "flexDevices": [
                {
                    "vehicleId": "vehicle1",
                    "state": {"__typename": "PluggedIn"},
                }
            ]
        }
    )
    assert flex_sensor.native_value == "PluggedIn"


async def test_vehicle_battery_sensor(mock_api, entry_id):
    """Test the VehicleBatterySensor."""
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    sensor = VehicleBatterySensor(
        mock_api, entry_id, device, {"battery": {"level": 79}}
    )
    sensor.hass = MagicMock()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.name == "My Car Battery Level"
    assert sensor.unique_id == "vehicle1_battery_level"
    assert sensor.native_value == 79
    assert sensor.device_info == {
        "identifiers": {(DOMAIN, "vehicle1")},
        "name": "My Car",
        "manufacturer": "Tibber",
    }

    # Test update from a later battery.level
    sensor.update_data({"battery": {"level": 85}})
    assert sensor.native_value == 85
    sensor.async_write_ha_state.assert_called_once()


def test_vehicle_battery_sensor_update_before_added_to_hass_is_a_noop(
    mock_api, entry_id
):
    """Regression: async_add_entities() registers an entity with hass as a
    background task, not synchronously. A vehicleState update landing
    before that finishes must not crash trying to write state."""
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    sensor = VehicleBatterySensor(
        mock_api, entry_id, device, {"battery": {"level": 79}}
    )
    sensor.async_write_ha_state = MagicMock()
    assert sensor.hass is None

    sensor.update_data({"battery": {"level": 85}})

    sensor.async_write_ha_state.assert_not_called()
    assert sensor.native_value == 79


async def test_vehicle_battery_sensor_manager_online_adds_sensor(mock_api):
    """The manager only creates the sensor once a vehicle is confirmed
    online; offline vehicles get number.py's BatteryLevelEntity instead."""
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    vehicle_devices = []
    async_add_entities = MagicMock()
    manager = _VehicleBatterySensorManager(
        mock_api, "test_entry_id", device, vehicle_devices, async_add_entities
    )
    vehicle_devices.append(manager)

    manager.update_data({"isAlive": True, "battery": {"level": 79}})

    assert manager not in vehicle_devices
    assert len(vehicle_devices) == 1
    entity = vehicle_devices[0]
    assert isinstance(entity, VehicleBatterySensor)
    assert entity.native_value == 79
    async_add_entities.assert_called_once_with([entity])


async def test_vehicle_battery_sensor_manager_offline_adds_nothing(mock_api):
    """Offline vehicles must not get this sensor at all."""
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    vehicle_devices = []
    async_add_entities = MagicMock()
    manager = _VehicleBatterySensorManager(
        mock_api, "test_entry_id", device, vehicle_devices, async_add_entities
    )
    vehicle_devices.append(manager)

    manager.update_data({"isAlive": False})

    assert vehicle_devices == []
    async_add_entities.assert_not_called()


@patch("custom_components.tibber_grid_reward.sensor.async_track_time_change")
async def test_vehicle_battery_sensor_setup(
    mock_track_time, mock_api, mock_hass, mock_config_entry
):
    """Test setup of VehicleBatterySensor in async_setup_entry."""
    mock_api.execute_query_blocks = AsyncMock(
        return_value={
            "vehicle_charging": {
                "sessionStartedAt": "2026-12-26T18:22:07+01:00",
                "currency": "EUR",
                "days": [],
                "summary": {"gridRewards": 0},
            }
        }
    )
    device = {"id": "vehicle1", "type": "vehicle", "name": "My Car"}
    mock_config_entry.data["flex_devices"] = [device]
    mock_hass.data[DOMAIN][mock_config_entry.entry_id] = {
        "api": mock_api,
        "public_api": None,
        "flex_devices": [device],
        "grid_reward_devices": [],
        "vehicle_devices": {"vehicle1": []},
        "daily_tracker": MagicMock(),
        "session_tracker": MagicMock(),
    }

    async_add_entities = MagicMock()
    await async_setup_entry(mock_hass, mock_config_entry, async_add_entities)

    # Nothing is created up front: online/offline kind isn't known yet.
    async_add_entities.assert_called_once()
    added_entities = async_add_entities.call_args[0][0]
    assert not any(isinstance(e, VehicleBatterySensor) for e in added_entities)
    reward_sensors = [
        e for e in added_entities if isinstance(e, VehicleGridRewardSensor)
    ]
    assert [e.unique_id for e in reward_sensors] == [
        "vehicle1_grid_rewards_last_session"
    ]
    # Daily Grid Rewards of all vehicles on the home device, reset at local
    # midnight; the listener is removed when the config entry unloads.
    history_sensors = [
        e for e in added_entities if isinstance(e, GridRewardsHistorySensor)
    ]
    assert [e.unique_id for e in history_sensors] == [
        "test_entry_id_vehicle_grid_rewards_today",
        "test_entry_id_vehicle_grid_rewards_week",
        "test_entry_id_vehicle_grid_rewards_month",
    ]
    history_coordinator = mock_hass.data[DOMAIN][mock_config_entry.entry_id][
        "grid_rewards_history_coordinator"
    ]
    mock_track_time.assert_called_once_with(
        mock_hass,
        history_coordinator.async_handle_midnight,
        hour=0,
        minute=0,
        second=0,
    )
    mock_config_entry.async_on_unload.assert_any_call(mock_track_time.return_value)
    assert "periods" in reward_sensors[0]._unrecorded_attributes
    assert reward_sensors[0].name == "My Car Grid Rewards Last Session"
    assert reward_sensors[0].native_unit_of_measurement == "EUR"
    assert reward_sensors[0].native_value == 0
    assert (
        "vehicle1"
        in (
            mock_hass.data[DOMAIN][mock_config_entry.entry_id][
                "vehicle_reward_coordinators"
            ]
        )
    )

    vehicle_devices = mock_hass.data[DOMAIN][mock_config_entry.entry_id][
        "vehicle_devices"
    ]["vehicle1"]
    assert len(vehicle_devices) == 1
    manager = vehicle_devices[0]
    assert isinstance(manager, _VehicleBatterySensorManager)

    # Once confirmed online, the manager adds the real sensor.
    async_add_entities.reset_mock()
    manager.update_data({"isAlive": True, "battery": {"level": 50}})
    async_add_entities.assert_called_once()
    battery_sensors = [
        e
        for e in async_add_entities.call_args[0][0]
        if isinstance(e, VehicleBatterySensor)
    ]
    assert len(battery_sensors) == 1
    assert battery_sensors[0] in vehicle_devices


async def test_battery_coordinator_and_sensors(mock_api, entry_id):
    """Test battery coordinator and all three battery sensor classes."""
    device = {"id": "battery1", "type": "battery", "name": "My Battery"}
    coordinator = MagicMock(spec=TibberBatteryDataCoordinator)
    coordinator.data = TibberBatteryData(
        savings={
            "TODAY": {"value": 15.5, "unit": "SEK", "kind": "TOTAL"},
            "WEEK": {"value": 110.0, "unit": "SEK", "kind": "TOTAL"},
            "MONTH": {"value": 450.2, "unit": "SEK", "kind": "TOTAL"},
        },
        activity=[
            {
                "from": "2026-09-19T10:00:00Z",
                "to": "2026-09-19T10:30:00Z",
                "reason": {"__typename": "HomeBatteryChargingAtLowPrice"},
                "secondaryReason": None,
            },
            {
                "from": "2026-09-19T10:30:00Z",
                "to": None,
                "reason": {"__typename": "HomeBatteryDischargingForGridRewards"},
                "secondaryReason": {"__typename": "HomeBatteryDischargingAtHighPrice"},
            },
        ],
        planned=[
            {
                "kind": "FORECAST",
                "time": "2026-09-19T14:00:00Z",
                "charged": 0,
                "discharged": 3000,
                "state_of_charge": 75.5,
            },
            {
                "kind": "FORECAST",
                "time": "2026-09-19T14:15:00Z",
                "charged": 0,
                "discharged": 2500,
                "state_of_charge": 68.2,
            },
        ],
    )

    # 1. Savings sensors
    savings_today = BatterySavingsSensor(
        coordinator, entry_id, device, BATTERY_SAVINGS_SENSORS[0]
    )
    assert savings_today.name == "My Battery Savings Today"
    assert savings_today.unique_id == "battery1_savings_today"
    assert savings_today.native_value == 15.5
    assert savings_today.native_unit_of_measurement == "SEK"
    assert savings_today.device_info == {
        "identifiers": {(DOMAIN, "battery1")},
        "name": "My Battery",
        "manufacturer": "Tibber",
    }

    savings_month = BatterySavingsSensor(
        coordinator, entry_id, device, BATTERY_SAVINGS_SENSORS[2]
    )
    assert savings_month.native_value == 450.2

    # Empty savings handling
    coordinator.data = TibberBatteryData(savings={}, activity=[], planned=[])
    assert savings_today.native_value is None
    assert savings_today.native_unit_of_measurement is None

    # 2. Activity sensor
    coordinator.data = TibberBatteryData(
        savings={},
        activity=[
            {
                "from": "2026-09-19T10:30:00Z",
                "to": None,
                "reason": {"__typename": "HomeBatteryDischargingForGridRewards"},
                "secondaryReason": {"__typename": "HomeBatteryDischargingAtHighPrice"},
            }
        ],
        planned=[],
    )
    activity_sensor = BatteryActivitySensor(
        coordinator, entry_id, device, BATTERY_ACTIVITY_SENSOR_DESCRIPTION
    )
    assert activity_sensor.name == "My Battery Activity Reason"
    assert activity_sensor.unique_id == "battery1_battery_activity_reason"
    assert activity_sensor.native_value == "discharging_for_grid_rewards"
    attrs = activity_sensor.extra_state_attributes
    assert attrs["reason_raw"] == "HomeBatteryDischargingForGridRewards"
    assert attrs["secondary_reason"] == "discharging_at_high_price"
    assert attrs["since"] == "2026-09-19T10:30:00Z"

    # Empty activity handling
    coordinator.data = TibberBatteryData(savings={}, activity=[], planned=[])
    assert activity_sensor.native_value is None
    assert activity_sensor.extra_state_attributes == {}

    # 3. Planned activity sensor
    coordinator.data = TibberBatteryData(
        savings={},
        activity=[],
        planned=[
            {
                "kind": "FORECAST",
                "time": "2026-09-19T14:00:00Z",
                "charged": 0,
                "discharged": 3000,
                "state_of_charge": 75.54,
            }
        ],
    )
    planned_sensor = BatteryPlannedActivitySensor(
        coordinator, entry_id, device, BATTERY_PLANNED_SENSOR_DESCRIPTION
    )
    assert planned_sensor.name == "My Battery Next Planned Activity"
    assert planned_sensor.unique_id == "battery1_battery_planned_activity"
    assert planned_sensor.native_value == dt_util.parse_datetime("2026-09-19T14:00:00Z")
    planned_attrs = planned_sensor.extra_state_attributes
    assert planned_attrs["next_action"] == "discharge"
    assert planned_attrs["next_power_w"] == 3000
    assert len(planned_attrs["forecast"]) == 1
    assert planned_attrs["forecast"][0]["state_of_charge"] == 75.5

    # Empty / below threshold forecast
    coordinator.data = TibberBatteryData(savings={}, activity=[], planned=[])
    assert planned_sensor.native_value is None
    empty_attrs = planned_sensor.extra_state_attributes
    assert empty_attrs["next_action"] is None
    assert empty_attrs["next_power_w"] is None
    assert empty_attrs["forecast"] == []


@patch("custom_components.tibber_grid_reward.sensor.async_track_time_change")
async def test_battery_sensor_setup_in_async_setup_entry(
    mock_track_time, mock_api, mock_hass, mock_config_entry
):
    """Test full setup of battery sensors with coordinator in async_setup_entry."""
    device = {"id": "battery1", "type": "battery", "name": "Homevolt"}
    mock_config_entry.data["flex_devices"] = [device]
    mock_config_entry.data["home_id"] = "home1"

    mock_hass.data[DOMAIN][mock_config_entry.entry_id] = {
        "api": mock_api,
        "public_api": None,
        "flex_devices": [device],
        "grid_reward_devices": [],
        "battery_coordinators": {},
        "vehicle_devices": {},
        "daily_tracker": MagicMock(),
        "session_tracker": MagicMock(),
    }

    mock_api.execute_query_blocks = AsyncMock(
        return_value={
            "savings": {"TODAY": {"value": 5.0, "unit": "SEK", "kind": "TOTAL"}},
            "activity": [],
            "planned": [],
        }
    )

    async_add_entities = MagicMock()
    await async_setup_entry(mock_hass, mock_config_entry, async_add_entities)

    async_add_entities.assert_called_once()
    added = async_add_entities.call_args[0][0]

    # Verify entities: 3 savings, 3 value items, 1 activity, 1 planned, 3 flex
    battery_savings = [e for e in added if isinstance(e, BatterySavingsSensor)]
    assert len(battery_savings) == 3
    value_item_sensors = [e for e in added if isinstance(e, BatteryValueItemSensor)]
    assert len(value_item_sensors) == 3
    # Daily Grid Rewards on the home device: only for the battery kind here.
    history_sensors = [e for e in added if isinstance(e, GridRewardsHistorySensor)]
    assert [e.unique_id for e in history_sensors] == [
        "test_entry_id_battery_grid_rewards_today",
        "test_entry_id_battery_grid_rewards_week",
        "test_entry_id_battery_grid_rewards_month",
    ]
    entry_data = mock_hass.data[DOMAIN][mock_config_entry.entry_id]
    history_coordinator = entry_data["grid_rewards_history_coordinator"]
    mock_track_time.assert_called_once_with(
        mock_hass,
        history_coordinator.async_handle_midnight,
        hour=0,
        minute=0,
        second=0,
    )
    mock_config_entry.async_on_unload.assert_any_call(mock_track_time.return_value)
    assert any(isinstance(e, BatteryActivitySensor) for e in added)
    assert any(isinstance(e, BatteryPlannedActivitySensor) for e in added)
    flex_sensors = [e for e in added if isinstance(e, FlexDeviceSensor)]
    assert len(flex_sensors) == 3

    # Verify coordinator was registered in entry_data
    coordinators = mock_hass.data[DOMAIN][mock_config_entry.entry_id][
        "battery_coordinators"
    ]
    assert "battery1" in coordinators
    assert isinstance(coordinators["battery1"], TibberBatteryDataCoordinator)


async def test_battery_coordinator_update_failure(mock_hass, mock_api):
    """Test coordinator update failure on API error."""
    coordinator = TibberBatteryDataCoordinator(mock_hass, mock_api, "home1", "battery1")
    mock_api.execute_query_blocks = AsyncMock(
        side_effect=TibberConnectionError("Connection lost")
    )

    with pytest.raises(UpdateFailed, match="Error communicating with Tibber API"):
        await coordinator._async_update_data()

    mock_api.execute_query_blocks = AsyncMock(
        side_effect=RuntimeError("Unexpected crash")
    )
    with pytest.raises(
        UpdateFailed, match="Unexpected error updating Tibber Battery battery1"
    ):
        await coordinator._async_update_data()


async def test_flex_device_grid_reward_reason_and_attributes(mock_api, entry_id):
    """Test FlexDeviceSensor grid reward reason and extra state attributes."""
    reason_desc = next(d for d in FLEX_DEVICE_SENSORS if d.key == "grid_reward_reason")
    state_desc = next(d for d in FLEX_DEVICE_SENSORS if d.key == "state")

    device = {"id": "bat1", "type": "battery", "name": "Homevolt"}
    reason_sensor = FlexDeviceSensor(mock_api, entry_id, device, reason_desc)
    state_sensor = FlexDeviceSensor(mock_api, entry_id, device, state_desc)
    reason_sensor.hass = MagicMock()
    state_sensor.hass = MagicMock()
    reason_sensor.async_write_ha_state = MagicMock()
    state_sensor.async_write_ha_state = MagicMock()

    # Delivering
    data_delivering = {
        "flexDevices": [
            {
                "batteryId": "bat1",
                "state": {
                    "__typename": "GridRewardDelivering",
                    "reason": "Battery discharging for rewards",
                },
            }
        ]
    }
    reason_sensor.update_data(data_delivering)
    state_sensor.update_data(data_delivering)
    assert reason_sensor.native_value == "Battery discharging for rewards"
    assert state_sensor.native_value == "GridRewardDelivering"
    assert reason_sensor.extra_state_attributes == {
        "state": "GridRewardDelivering",
        "reason": "Battery discharging for rewards",
    }

    # Unavailable
    data_unavailable = {
        "flexDevices": [
            {
                "batteryId": "bat1",
                "state": {
                    "__typename": "GridRewardUnavailable",
                    "reasons": ["BATTERY_EMPTY", "OFFLINE"],
                },
            }
        ]
    }
    reason_sensor.update_data(data_unavailable)
    assert reason_sensor.native_value == "BATTERY_EMPTY, OFFLINE"
    assert reason_sensor.extra_state_attributes == {
        "state": "GridRewardUnavailable",
        "reasons": ["BATTERY_EMPTY", "OFFLINE"],
    }

    # Available
    data_available = {
        "flexDevices": [
            {
                "batteryId": "bat1",
                "state": {
                    "__typename": "GridRewardAvailable",
                    "kind": "DISCHARGE",
                },
            }
        ]
    }
    reason_sensor.update_data(data_available)
    assert reason_sensor.native_value == "DISCHARGE"
    assert reason_sensor.extra_state_attributes == {
        "state": "GridRewardAvailable",
        "kind": "DISCHARGE",
    }


def test_battery_value_item_sensors(mock_api, entry_id):
    """Test the per-kind battery value sensors."""
    device = {"id": "battery1", "type": "battery", "name": "Solis"}
    coordinator = MagicMock(spec=TibberBatteryDataCoordinator)
    coordinator.data = TibberBatteryData(
        savings={},
        activity=[],
        planned=[],
        value_items={
            "WEEK": {
                "GRID_REWARD_INCL_VAT": {
                    "value": 0.52,
                    "unit": "EUR",
                    "kind": "GRID_REWARD_INCL_VAT",
                },
            },
            "MONTH": {
                "TOTAL": {"value": 59.40, "unit": "EUR", "kind": "TOTAL"},
                "EARNING_SAVINGS": {
                    "value": 58.88,
                    "unit": "EUR",
                    "kind": "EARNING_SAVINGS",
                },
                "GRID_REWARD_INCL_VAT": {
                    "value": 0.52,
                    "unit": "EUR",
                    "kind": "GRID_REWARD_INCL_VAT",
                },
            },
        },
    )
    by_key = {
        d.key: BatteryValueItemSensor(coordinator, entry_id, device, d)
        for d in BATTERY_VALUE_ITEM_SENSORS
    }
    # Grid Rewards come from the daily history on the home device instead.
    assert set(by_key) == {
        "earning_savings_today",
        "earning_savings_week",
        "earning_savings_month",
    }

    month_savings = by_key["earning_savings_month"]
    assert month_savings.name == "Solis Earning Savings This Month"
    assert month_savings.unique_id == "battery1_earning_savings_month"
    assert month_savings.native_value == 58.88
    assert month_savings.native_unit_of_measurement == "EUR"
    assert month_savings.device_info["identifiers"] == {(DOMAIN, "battery1")}

    # Kind missing for this period, or period missing entirely
    assert by_key["earning_savings_week"].native_value is None
    assert by_key["earning_savings_today"].native_value is None
    assert by_key["earning_savings_today"].native_unit_of_measurement is None

    coordinator.data = TibberBatteryData()
    assert month_savings.native_value is None
