"""Tests for the home's daily Grid Rewards by kind of device."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.tibber_grid_reward.const import DOMAIN
from custom_components.tibber_grid_reward.coordinator import TibberBlockData
from custom_components.tibber_grid_reward.grid_rewards_history import (
    GridRewardsHistoryBlock,
    TibberGridRewardsHistoryCoordinator,
    create_grid_rewards_history_composer,
    total_for_period,
)
from custom_components.tibber_grid_reward.query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
)
from custom_components.tibber_grid_reward.sensor import (
    GRID_REWARDS_HISTORY_SENSORS,
    GridRewardsHistorySensor,
)

# December 2026 as the Tibber app received it: (day, batteryRewards,
# vehicleRewards). Tibber reports a day without rewards as null.
DECEMBER = [
    (1, None, 0.2662), (2, None, 0), (3, None, None), (4, None, None),
    (5, None, None), (6, None, None), (7, None, 0.1331), (8, None, 0.2057),
    (9, None, 0.3267), (10, None, 0.242), (11, None, 0.1573), (12, None, None),
    (13, None, 0.4114), (14, None, None), (15, None, None), (16, None, 0.2178),
    (17, None, None), (18, None, 0.0726), (19, None, 0.1936), (20, None, None),
    (21, None, 0.0363), (22, 0.0242, 0.5929), (23, None, 0.1694),
    (24, 0.3267, None), (25, 0.1452, None), (26, 0.0242, None),
    (27, 0.363, 0.4961), (28, 0.0484, 0.3146), (29, None, None),
    (30, None, None), (31, None, None),
]  # fmt: skip


def _item(year, month, day, battery, vehicle):
    start = date(year, month, day)
    return {
        "from": f"{start.isoformat()}T00:00:00+01:00",
        "to": "ignored",
        "batteryRewards": battery,
        "vehicleRewards": vehicle,
        "totalReward": round((battery or 0) + (vehicle or 0), 4),
    }


CURRENT = {
    "from": "2026-12-01T00:00:00+01:00",
    "to": "2027-01-01T00:00:00+01:00",
    "currency": "EUR",
    "chart": {"items": [_item(2026, 12, *day) for day in DECEMBER]},
}


@pytest.fixture(autouse=True)
def amsterdam_time_zone():
    """Run every test in the Europe/Amsterdam time zone."""
    original = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Amsterdam"))
    yield
    dt_util.set_default_time_zone(original)


def _parsed(previous=None):
    root = {"gridRewardsHistoryPeriod": CURRENT}
    if previous is not None:
        root["gridRewardsPreviousMonth"] = previous
    return GridRewardsHistoryBlock().parse_response(root)


def test_query_and_variables():
    """The query matches the app's, plus the previous month when needed."""
    composer = create_grid_rewards_history_composer()
    query = composer.build_query()
    assert "query GetGridRewardsHistory(" in query
    assert "$homeId: String!" in query
    assert "$grMonthFrom: String!" in query
    assert "$grWeekInPreviousMonth: Boolean!" in query
    assert (
        "gridRewardsHistoryPeriod(from: $grMonthFrom, to: $grMonthTo, "
        "resolution: monthly)" in query
    )
    assert "@include(if: $grWeekInPreviousMonth)" in query
    assert "$deviceId" not in query
    assert "grid_rewards_history" in GLOBAL_QUERY_BLOCK_REGISTRY

    # Same from/to as the app sent on 28 December, local midnight in UTC.
    variables = composer.build_variables(
        datetime(2026, 12, 28, 10, 58, tzinfo=UTC), "home1"
    )
    assert variables == {
        "homeId": "home1",
        "grMonthFrom": "2026-11-30T23:00:00Z",
        "grMonthTo": "2026-12-31T23:00:00Z",
        "grPreviousFrom": "2026-10-31T23:00:00Z",
        "grWeekInPreviousMonth": False,
    }

    # Friday 1 January 2027: the week started on Monday 28 December.
    variables = composer.build_variables(
        datetime(2027, 1, 1, 9, 0, tzinfo=UTC), "home1"
    )
    assert variables["grMonthFrom"] == "2026-12-31T23:00:00Z"
    assert variables["grMonthTo"] == "2027-01-31T23:00:00Z"
    assert variables["grPreviousFrom"] == "2026-11-30T23:00:00Z"
    assert variables["grWeekInPreviousMonth"] is True


def test_parse_response():
    """Days are keyed by local date; null amounts become 0."""
    parsed = _parsed()
    assert parsed["currency"] == "EUR"
    assert parsed["from"] == "2026-12-01T00:00:00+01:00"
    assert parsed["days"]["2026-12-28"] == {
        "battery": 0.0484,
        "vehicle": 0.3146,
        "total": 0.363,
    }
    assert parsed["days"]["2026-12-03"] == {
        "battery": 0.0,
        "vehicle": 0.0,
        "total": 0.0,
    }

    block = GridRewardsHistoryBlock()
    assert block.parse_response({}) == {}
    assert block.parse_response({"gridRewardsHistoryPeriod": None}) == {}
    malformed = block.parse_response(
        {
            "gridRewardsHistoryPeriod": {
                "from": "2026-12-01T00:00:00+01:00",
                "to": "2027-01-01T00:00:00+01:00",
                "chart": {
                    "items": [
                        None,
                        {"from": None, "batteryRewards": 1},
                        {"from": "not a date", "batteryRewards": 1},
                        {"from": "2026-12-05T00:00:00+01:00", "batteryRewards": "x"},
                    ]
                },
            }
        }
    )
    assert malformed["days"] == {
        "2026-12-05": {"battery": 0.0, "vehicle": 0.0, "total": 0.0}
    }


def test_totals_match_the_app():
    """Today, week and month match the amounts the Tibber app shows."""
    history = _parsed()
    monday = date(2026, 12, 28)
    assert total_for_period(history, "battery", "TODAY", monday) == 0.0484
    assert total_for_period(history, "vehicle", "TODAY", monday) == 0.3146
    assert total_for_period(history, "total", "TODAY", monday) == 0.363
    # Week starts on Monday: only today so far.
    assert total_for_period(history, "battery", "WEEK", monday) == 0.0484
    assert total_for_period(history, "battery", "MONTH", monday) == 0.9317
    assert total_for_period(history, "vehicle", "MONTH", monday) == 3.8357

    sunday = date(2026, 12, 27)
    assert total_for_period(history, "battery", "TODAY", sunday) == 0.363
    # 21-27 December
    assert total_for_period(history, "battery", "WEEK", sunday) == 0.8833
    assert total_for_period(history, "vehicle", "WEEK", sunday) == 1.2947

    # A day without rewards is 0, not unknown.
    assert total_for_period(history, "battery", "TODAY", date(2026, 12, 29)) == 0

    with pytest.raises(ValueError):
        total_for_period(history, "battery", "YEAR", monday)


def test_week_across_months():
    """The previous month completes a week that started in it."""
    january = {
        "from": "2027-01-01T00:00:00+01:00",
        "to": "2027-02-01T00:00:00+01:00",
        "currency": "EUR",
        "chart": {"items": [_item(2027, 1, 1, 0.1, 0.2)]},
    }
    history = GridRewardsHistoryBlock().parse_response(
        {"gridRewardsHistoryPeriod": january, "gridRewardsPreviousMonth": CURRENT}
    )
    friday = date(2027, 1, 1)
    # 28-31 December plus 1 January
    assert total_for_period(history, "battery", "WEEK", friday) == 0.1484
    assert total_for_period(history, "vehicle", "WEEK", friday) == 0.5146
    # The month and today only count January.
    assert total_for_period(history, "battery", "MONTH", friday) == 0.1
    assert total_for_period(history, "battery", "TODAY", friday) == 0.1


def test_totals_unknown_without_data_for_today():
    """No data, or data of another month (before the next poll): unknown."""
    assert total_for_period(None, "battery", "TODAY", date(2026, 12, 28)) is None
    assert total_for_period({}, "battery", "TODAY", date(2026, 12, 28)) is None
    history = _parsed()
    assert total_for_period(history, "battery", "TODAY", date(2027, 1, 1)) is None
    assert total_for_period(history, "battery", "MONTH", date(2026, 11, 30)) is None
    assert (
        total_for_period(
            {"from": None, "to": None, "days": {}}, "battery", "TODAY", date.today()
        )
        is None
    )
    assert (
        total_for_period(
            {"from": "x", "to": "y", "days": {}}, "battery", "TODAY", date.today()
        )
        is None
    )
    # Truthy non-strings are not dates either.
    assert (
        total_for_period(
            {"from": 1, "to": ["x"], "days": {}}, "battery", "TODAY", date.today()
        )
        is None
    )


def test_sensors():
    """The sensors sit on the home device, one per kind and period."""
    coordinator = MagicMock(spec=TibberGridRewardsHistoryCoordinator)
    coordinator.data = TibberBlockData({"grid_rewards_history": _parsed()})
    sensors = {
        d.key: GridRewardsHistorySensor(coordinator, "entry1", d)
        for d in GRID_REWARDS_HISTORY_SENSORS
    }
    assert set(sensors) == {
        "battery_grid_rewards_today",
        "battery_grid_rewards_week",
        "battery_grid_rewards_month",
        "vehicle_grid_rewards_today",
        "vehicle_grid_rewards_week",
        "vehicle_grid_rewards_month",
    }
    battery_today = sensors["battery_grid_rewards_today"]
    assert battery_today.name == "Battery Grid Rewards Today"
    assert battery_today.unique_id == "entry1_battery_grid_rewards_today"
    assert battery_today.device_info["identifiers"] == {(DOMAIN, "entry1")}
    assert battery_today.native_unit_of_measurement == "EUR"

    with patch.object(
        dt_util,
        "now",
        return_value=datetime(2026, 12, 28, 12, tzinfo=ZoneInfo("Europe/Amsterdam")),
    ):
        assert battery_today.native_value == 0.0484
        assert sensors["vehicle_grid_rewards_today"].native_value == 0.3146
        assert sensors["battery_grid_rewards_month"].native_value == 0.9317

    coordinator.data = None
    assert battery_today.native_value is None
    assert battery_today.native_unit_of_measurement is None


async def test_coordinator_and_midnight(hass):
    """The coordinator polls the home, and starts a new day at midnight."""
    api = MagicMock()
    api.execute_query_blocks = AsyncMock(
        return_value={"grid_rewards_history": _parsed()}
    )
    coordinator = TibberGridRewardsHistoryCoordinator(hass, api, "home1")
    assert coordinator.always_update is False
    assert coordinator.device_id is None
    assert coordinator.name == "Tibber Grid Rewards History home1"

    await coordinator.async_refresh()
    assert coordinator.data.get("grid_rewards_history")["currency"] == "EUR"
    _, kwargs = api.execute_query_blocks.call_args
    assert kwargs["device_id"] is None

    listener = MagicMock()
    unsubscribe = coordinator.async_add_listener(listener)
    try:
        api.execute_query_blocks.reset_mock()
        coordinator.async_handle_midnight(datetime.now(UTC))
        listener.assert_called()
        await hass.async_block_till_done()
        api.execute_query_blocks.assert_awaited()
    finally:
        unsubscribe()
        await coordinator.async_shutdown()


async def test_midnight_refresh_bound_to_config_entry(hass):
    """With a config entry, the midnight refresh is cancelled on unload."""
    entry = MagicMock()
    api = MagicMock()
    coordinator = TibberGridRewardsHistoryCoordinator(
        hass, api, "home1", config_entry=entry
    )
    assert coordinator.config_entry is entry
    coordinator.async_handle_midnight(datetime.now(UTC))

    entry.async_create_background_task.assert_called_once()
    args, kwargs = entry.async_create_background_task.call_args
    assert args[0] is hass
    assert kwargs["name"] == "tibber_grid_reward grid rewards history refresh"
    args[1].close()  # the refresh coroutine, never awaited by the mock
