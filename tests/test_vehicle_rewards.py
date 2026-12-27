"""Tests for per-vehicle Grid Rewards."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.coordinator import TibberBlockData
from custom_components.tibber_grid_reward.query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
)
from custom_components.tibber_grid_reward.sensor import (
    VEHICLE_GRID_REWARD_SENSOR_DESCRIPTION,
    VEHICLE_GRID_REWARD_TODAY_SENSOR_DESCRIPTION,
    VehicleGridRewardSensor,
    VehicleGridRewardTodaySensor,
)
from custom_components.tibber_grid_reward.vehicle_rewards import (
    TibberVehicleRewardCoordinator,
    VehicleChargingBlock,
    VehicleTodayRewards,
    create_vehicle_charging_composer,
    rewards_started_on,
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


@pytest.fixture(autouse=True)
def amsterdam_time_zone():
    """Run every test in the Europe/Amsterdam time zone."""
    original = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Amsterdam"))
    yield
    dt_util.set_default_time_zone(original)


@pytest.fixture
def today_rewards():
    """Return a VehicleTodayRewards with a mocked store."""
    with patch(
        "custom_components.tibber_grid_reward.vehicle_rewards.Store"
    ) as store_cls:
        store = store_cls.return_value
        store.async_load = AsyncMock(return_value=None)
        store.async_delay_save = MagicMock()
        yield VehicleTodayRewards(MagicMock(), "vehicle1")


def _at(year, month, day, hour=12):
    """Return a fixed 'now' in local time."""
    return datetime(year, month, day, hour, tzinfo=ZoneInfo("Europe/Amsterdam"))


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


def test_rewards_started_on():
    """Only periods that started on the given local day count."""
    assert rewards_started_on(SESSION, date(2026, 12, 27)) == 0.224
    assert rewards_started_on(SESSION, date(2026, 12, 26)) == 0
    charging = {
        "days": [
            {
                "periods": [
                    # 23:30 UTC on the 26th is 00:30 on the 27th in Amsterdam
                    {"startAt": "2026-12-26T23:30:00+00:00", "gridReward": 0.1},
                    {"startAt": "2026-12-27T10:00:00+01:00", "gridReward": "x"},
                    {"startAt": None, "gridReward": 0.2},
                ]
            }
        ]
    }
    assert rewards_started_on(charging, date(2026, 12, 27)) == 0.1


def test_today_rewards_replaces_revised_session(today_rewards):
    """A later snapshot of the same session replaces its amount."""
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        assert today_rewards.update(SESSION) is True
        assert today_rewards.total == 0.224
        assert today_rewards.currency == "EUR"
        assert today_rewards.update(SESSION) is False

        revised = {
            **SESSION,
            "days": [
                {
                    "periods": [
                        {"startAt": "2026-12-27T00:46:42+01:00", "gridReward": 0.03},
                        {"startAt": "2026-12-27T01:00:00+01:00", "gridReward": 0.05},
                        {"startAt": "2026-12-27T07:45:41+01:00", "gridReward": 0.144},
                    ]
                }
            ],
        }
        # Same total after the split: nothing to save, nothing counted twice.
        assert today_rewards.update(revised) is False
        assert today_rewards.total == 0.224

        revised["days"][0]["periods"].append(
            {"startAt": "2026-12-27T09:44:13+01:00", "gridReward": 0.048}
        )
        assert today_rewards.update(revised) is True
        assert today_rewards.total == 0.272
    today_rewards._store.async_delay_save.assert_called()


def test_today_rewards_keeps_earlier_session(today_rewards):
    """A session that ended earlier today still counts after a new one starts."""
    new_session = {
        "sessionStartedAt": "2026-12-27T17:00:00+01:00",
        "currency": "EUR",
        "days": [
            {"periods": [{"startAt": "2026-12-27T18:00:00+01:00", "gridReward": 0.05}]}
        ],
    }
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27, 19)):
        today_rewards.update(SESSION)
        today_rewards.update(new_session)
        assert today_rewards.total == 0.274
        # A snapshot without rewards or session changes nothing.
        assert today_rewards.update(None) is False
        assert today_rewards.update({"sessionStartedAt": "x", "days": []}) is False


def test_today_rewards_resets_on_new_day(today_rewards):
    """Yesterday's amounts are dropped, also before the next update."""
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        today_rewards.update(SESSION)
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 28, 0)):
        assert today_rewards.total == 0
        # Yesterday's periods of the still-listed session don't count today.
        assert today_rewards.update(SESSION) is True
        assert today_rewards.total == 0
        assert today_rewards._sessions == {}


def test_today_rewards_session_key_fallback(today_rewards):
    """Without sessionStartedAt the first period start identifies the session."""
    charging = {
        "days": [
            {"periods": [{"startAt": "2026-12-27T01:00:00+01:00", "gridReward": 0.1}]}
        ]
    }
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        today_rewards.update(charging)
    assert today_rewards._sessions == {"2026-12-27T01:00:00+01:00": 0.1}


async def test_today_rewards_load(today_rewards):
    """Stored amounts and currency are restored; bad data is ignored."""
    today_rewards._store.async_load = AsyncMock(
        return_value={
            "date": "2026-12-27",
            "sessions": {"s1": 0.25},
            "currency": "EUR",
        }
    )
    await today_rewards.async_load()
    assert today_rewards.currency == "EUR"
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        assert today_rewards.total == 0.25
    assert today_rewards._data_to_save() == {
        "date": "2026-12-27",
        "sessions": {"s1": 0.25},
        "currency": "EUR",
    }

    fresh = VehicleTodayRewards(MagicMock(), "vehicle2")
    fresh._store = MagicMock()
    for stored in (
        None,
        {"date": 1, "sessions": {}},
        {"date": "x", "sessions": {"s": "y"}},
    ):
        fresh._store.async_load = AsyncMock(return_value=stored)
        await fresh.async_load()
        assert fresh._date is None
        assert fresh._sessions == {}


async def test_vehicle_reward_coordinator(today_rewards):
    """The coordinator queries its own vehicle and updates today's rewards."""
    hass = MagicMock(spec=HomeAssistant)
    api = MagicMock()
    api.execute_query_blocks = AsyncMock(return_value={"vehicle_charging": SESSION})
    coordinator = TibberVehicleRewardCoordinator(
        hass, api, "home1", "vehicle1", today_rewards
    )
    assert coordinator.device_id == "vehicle1"
    assert coordinator.name == "Tibber Vehicle vehicle1"
    assert coordinator.always_update is True

    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        data = await coordinator._async_update_data()
        assert isinstance(data, TibberBlockData)
        assert data.get("vehicle_charging") == SESSION
        assert today_rewards.total == 0.224
    _, kwargs = api.execute_query_blocks.call_args
    assert kwargs["device_id"] == "vehicle1"


def test_vehicle_grid_reward_today_sensor(today_rewards):
    """The Today sensor shows today's stored total."""
    coordinator = MagicMock(spec=TibberVehicleRewardCoordinator)
    coordinator.today = today_rewards
    coordinator.data = TibberBlockData({"vehicle_charging": SESSION})
    device = {"id": "vehicle1", "type": "vehicle", "name": "Jarvis"}
    sensor = VehicleGridRewardTodaySensor(
        coordinator, "entry1", device, VEHICLE_GRID_REWARD_TODAY_SENSOR_DESCRIPTION
    )
    assert sensor.name == "Jarvis Grid Rewards Today"
    assert sensor.unique_id == "vehicle1_grid_rewards_today"
    assert sensor.extra_state_attributes is None
    with patch.object(dt_util, "now", return_value=_at(2026, 12, 27)):
        assert sensor.native_value == 0
        today_rewards.update(SESSION)
        assert sensor.native_value == 0.224
    assert sensor.native_unit_of_measurement == "EUR"
    # Before Tibber has answered, the stored currency is used.
    coordinator.data = None
    assert sensor.native_unit_of_measurement == "EUR"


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
