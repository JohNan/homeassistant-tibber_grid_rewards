"""Tests for per-vehicle Grid Rewards."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant

from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.coordinator import TibberBlockData
from custom_components.tibber_grid_reward.query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
)
from custom_components.tibber_grid_reward.sensor import (
    VEHICLE_GRID_REWARD_SENSOR_DESCRIPTION,
    VehicleGridRewardSensor,
)
from custom_components.tibber_grid_reward.vehicle_rewards import (
    TibberVehicleRewardCoordinator,
    VehicleChargingBlock,
    create_vehicle_charging_composer,
)

# Shaped after a real vehicle.charging response.
SESSION = {
    "sessionStartedAt": "2026-12-26T18:22:07+01:00",
    "currency": "EUR",
    "days": [
        None,
        {
            "date": "2026-12-26",
            "periods": [
                {
                    "startAt": "2026-12-26T18:22:08+01:00",
                    "stopAt": "2026-12-27T00:46:42+01:00",
                    "type": "no_activity",
                    "gridReward": None,
                }
            ],
        },
        {
            "date": "2026-12-27",
            "periods": [
                None,
                {
                    "startAt": "2026-12-27T00:46:42+01:00",
                    "stopAt": "2026-12-27T01:16:56+01:00",
                    "type": "grid_reward_charging",
                    "gridReward": 0.08,
                },
                {
                    "startAt": "2026-12-27T07:45:41+01:00",
                    "stopAt": "2026-12-27T08:30:43+01:00",
                    "type": "grid_reward_paused",
                    "gridReward": 0.144,
                },
            ],
        },
    ],
    "summary": {"gridRewards": 0.224},
}


def test_vehicle_charging_block_query():
    """The block queries the vehicle at the me root with its own variable."""
    composer = create_vehicle_charging_composer()
    query = composer.build_query()
    assert "query GetVehicleCharging($vehicleId: String!)" in query
    assert "vehicle(id: $vehicleId)" in query
    assert "gridRewards" in query
    assert "$homeId" not in query

    variables = composer.build_variables(datetime.now(UTC), "home1", "vehicle1")
    assert variables == {"vehicleId": "vehicle1"}
    assert "vehicle_charging" in GLOBAL_QUERY_BLOCK_REGISTRY


def test_vehicle_charging_block_parse():
    """The block returns the charging object, or an empty dict."""
    composer = create_vehicle_charging_composer()
    parsed = composer.parse_response(
        {"data": {"me": {"vehicle": {"charging": SESSION}}}}
    )
    assert parsed["vehicle_charging"] == SESSION

    block = VehicleChargingBlock()
    assert block.parse_response({}) == {}
    assert block.parse_response({"vehicle": None}) == {}
    assert block.parse_response({"vehicle": {"charging": None}}) == {}


async def test_vehicle_reward_coordinator():
    """The coordinator queries the charging data of its own vehicle."""
    hass = MagicMock(spec=HomeAssistant)
    api = MagicMock()
    api.execute_query_blocks = AsyncMock(return_value={"vehicle_charging": SESSION})
    coordinator = TibberVehicleRewardCoordinator(hass, api, "home1", "vehicle1")
    assert coordinator.device_id == "vehicle1"
    assert coordinator.name == "Tibber Vehicle vehicle1"
    assert coordinator.always_update is False

    data = await coordinator._async_update_data()
    assert isinstance(data, TibberBlockData)
    assert data.get("vehicle_charging") == SESSION
    _, kwargs = api.execute_query_blocks.call_args
    assert kwargs["device_id"] == "vehicle1"


def test_vehicle_grid_reward_sensor():
    """The sensor shows the session total and its periods."""
    coordinator = MagicMock(spec=TibberVehicleRewardCoordinator)
    coordinator.data = TibberBlockData({"vehicle_charging": SESSION})
    device = {"id": "vehicle1", "type": "vehicle", "name": "Jarvis"}
    sensor = VehicleGridRewardSensor(
        coordinator, "entry1", device, VEHICLE_GRID_REWARD_SENSOR_DESCRIPTION
    )
    assert sensor.name == "Jarvis Grid Rewards Last Session"
    assert sensor.unique_id == "vehicle1_grid_rewards_last_session"
    assert sensor.device_info["identifiers"] == {(DOMAIN, "vehicle1")}
    assert sensor.native_value == 0.224
    assert sensor.native_unit_of_measurement == "EUR"
    assert sensor.extra_state_attributes == {
        "session_started_at": "2026-12-26T18:22:07+01:00",
        "periods": [
            {
                "start": "2026-12-26T18:22:08+01:00",
                "end": "2026-12-27T00:46:42+01:00",
                "type": "no_activity",
                "grid_reward": None,
            },
            {
                "start": "2026-12-27T00:46:42+01:00",
                "end": "2026-12-27T01:16:56+01:00",
                "type": "grid_reward_charging",
                "grid_reward": 0.08,
            },
            {
                "start": "2026-12-27T07:45:41+01:00",
                "end": "2026-12-27T08:30:43+01:00",
                "type": "grid_reward_paused",
                "grid_reward": 0.144,
            },
        ],
    }

    coordinator.data = None
    assert sensor.native_value is None
    assert sensor.native_unit_of_measurement is None
    assert sensor.extra_state_attributes == {
        "session_started_at": None,
        "periods": [],
    }
