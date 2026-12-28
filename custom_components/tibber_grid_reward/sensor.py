"""Platform for sensor integration."""

import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import TibberBatteryDataCoordinator
from .grid_rewards_history import (
    TibberGridRewardsHistoryCoordinator,
    total_for_period,
)
from .public_client import TibberPublicAPI
from .vehicle_rewards import TibberVehicleRewardCoordinator

_LOGGER = logging.getLogger(__name__)


PRICE_SENSOR_DESCRIPTION = SensorEntityDescription(
    key="current_price",
    name="Current Price",
)


BATTERY_SAVINGS_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="TODAY",
        name="Savings Today",
        device_class=SensorDeviceClass.MONETARY,
    ),
    SensorEntityDescription(
        key="WEEK",
        name="Savings This Week",
        device_class=SensorDeviceClass.MONETARY,
    ),
    SensorEntityDescription(
        key="MONTH",
        name="Savings This Month",
        device_class=SensorDeviceClass.MONETARY,
    ),
)


@dataclass(frozen=True, kw_only=True)
class BatteryValueItemSensorEntityDescription(SensorEntityDescription):
    """Describes a battery value item sensor: one kind for one period."""

    period: str
    kind: str


_PERIOD_NAMES = {"TODAY": "Today", "WEEK": "This Week", "MONTH": "This Month"}

BATTERY_VALUE_ITEM_SENSORS: tuple[BatteryValueItemSensorEntityDescription, ...] = tuple(
    BatteryValueItemSensorEntityDescription(
        key=f"{kind.lower()}_{period.lower()}",
        name=f"{label} {_PERIOD_NAMES[period]}",
        device_class=SensorDeviceClass.MONETARY,
        icon=icon,
        period=period,
        kind=kind,
    )
    for kind, label, icon in (("EARNING_SAVINGS", "Earning Savings", "mdi:cash-plus"),)
    for period in ("TODAY", "WEEK", "MONTH")
)


VEHICLE_GRID_REWARD_SENSOR_DESCRIPTION = SensorEntityDescription(
    key="grid_rewards_last_session",
    name="Grid Rewards Last Session",
    device_class=SensorDeviceClass.MONETARY,
    icon="mdi:transmission-tower",
)


@dataclass(frozen=True, kw_only=True)
class GridRewardsHistorySensorEntityDescription(SensorEntityDescription):
    """Describes a home Grid Rewards sensor for one kind of device and period."""

    kind: str
    period: str


GRID_REWARDS_HISTORY_SENSORS: tuple[GridRewardsHistorySensorEntityDescription, ...] = (
    tuple(
        GridRewardsHistorySensorEntityDescription(
            key=f"{kind}_grid_rewards_{period.lower()}",
            name=f"{label} Grid Rewards {_PERIOD_NAMES[period]}",
            device_class=SensorDeviceClass.MONETARY,
            icon=icon,
            kind=kind,
            period=period,
        )
        for kind, label, icon in (
            ("battery", "Battery", "mdi:home-battery"),
            ("vehicle", "Vehicle", "mdi:car-electric"),
        )
        for period in ("TODAY", "WEEK", "MONTH")
    )
)

BATTERY_ACTIVITY_SENSOR_DESCRIPTION = SensorEntityDescription(
    key="battery_activity_reason",
    name="Activity Reason",
    icon="mdi:home-battery",
)

BATTERY_PLANNED_SENSOR_DESCRIPTION = SensorEntityDescription(
    key="battery_planned_activity",
    name="Next Planned Activity",
    device_class=SensorDeviceClass.TIMESTAMP,
    icon="mdi:calendar-clock",
)

# Tibber reports the reason as a GraphQL type name. Strip the shared prefix and
# expose snake_case so the value reads as a state rather than a class name:
# HomeBatteryChargingForGridRewards -> charging_for_grid_rewards
_REASON_PREFIX = "HomeBattery"


def _reason_to_state(typename: str | None) -> str | None:
    """Turn a reason type name into a snake_case sensor state."""
    if not typename:
        return None
    name = typename.removeprefix(_REASON_PREFIX)
    out = []
    for i, char in enumerate(name):
        if char.isupper() and i:
            out.append("_")
        out.append(char.lower())
    return "".join(out)


# Below this the interval is noise rather than a planned event.
PLANNED_POWER_THRESHOLD_W = 100


GRID_REWARD_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="grid_reward_state",
        name="Grid Reward State",
    ),
    SensorEntityDescription(
        key="grid_reward_reason",
        name="Grid Reward Reason",
    ),
    SensorEntityDescription(
        key="grid_reward_current_month",
        name="Grid Reward Current Month",
        device_class=SensorDeviceClass.MONETARY,
    ),
    SensorEntityDescription(
        key="grid_reward_current_day",
        name="Grid Reward Current Day",
        device_class=SensorDeviceClass.MONETARY,
    ),
    SensorEntityDescription(
        key="last_reward_session",
        name="Last Reward Session",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    SensorEntityDescription(
        key="current_reward_session",
        name="Current Reward Session",
        device_class=SensorDeviceClass.MONETARY,
    ),
)

FLEX_DEVICE_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="state",
        name="State",
    ),
    SensorEntityDescription(
        key="grid_reward_reason",
        name="Grid Reward Reason",
    ),
    SensorEntityDescription(
        key="connectivity",
        name="Connectivity",
    ),
)

VEHICLE_BATTERY_SENSOR_DESCRIPTION = SensorEntityDescription(
    key="battery_level",
    name="Battery Level",
    device_class=SensorDeviceClass.BATTERY,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
)


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Set up the sensor platform."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    api = entry_data["api"]
    public_api = entry_data.get("public_api")
    flex_devices = entry_data["flex_devices"]
    daily_tracker = entry_data["daily_tracker"]
    session_tracker = entry_data["session_tracker"]

    sensors = []
    if public_api:
        sensors.append(
            PriceSensor(
                public_api,
                config_entry.data["home_id"],
                config_entry.entry_id,
                PRICE_SENSOR_DESCRIPTION,
            )
        )

    grid_reward_sensors = []
    for description in GRID_REWARD_SENSORS:
        if description.key == "grid_reward_current_day":
            grid_reward_sensors.append(
                GridRewardCurrentDaySensor(
                    api, config_entry.entry_id, daily_tracker, description
                )
            )
        elif description.key in ("last_reward_session", "current_reward_session"):
            grid_reward_sensors.append(
                RewardSessionSensor(
                    api, config_entry.entry_id, session_tracker, description
                )
            )
        else:
            grid_reward_sensors.append(
                GridRewardSensor(api, config_entry.entry_id, description)
            )

    for device in flex_devices:
        for description in FLEX_DEVICE_SENSORS:
            grid_reward_sensors.append(
                FlexDeviceSensor(api, config_entry.entry_id, device, description)
            )
        if device.get("type") == "battery":
            battery_id = device["id"]
            battery_coordinators = entry_data.setdefault("battery_coordinators", {})
            if battery_id not in battery_coordinators:
                coordinator = TibberBatteryDataCoordinator(
                    hass,
                    api,
                    config_entry.data["home_id"],
                    battery_id,
                    config_entry=config_entry,
                )
                battery_coordinators[battery_id] = coordinator
            else:
                coordinator = battery_coordinators[battery_id]

            await coordinator.async_config_entry_first_refresh()

            sensors.extend(
                BatterySavingsSensor(
                    coordinator, config_entry.entry_id, device, description
                )
                for description in BATTERY_SAVINGS_SENSORS
            )
            sensors.extend(
                BatteryValueItemSensor(
                    coordinator, config_entry.entry_id, device, description
                )
                for description in BATTERY_VALUE_ITEM_SENSORS
            )
            sensors.append(
                BatteryActivitySensor(
                    coordinator,
                    config_entry.entry_id,
                    device,
                    BATTERY_ACTIVITY_SENSOR_DESCRIPTION,
                )
            )
            sensors.append(
                BatteryPlannedActivitySensor(
                    coordinator,
                    config_entry.entry_id,
                    device,
                    BATTERY_PLANNED_SENSOR_DESCRIPTION,
                )
            )
        if device.get("type") == "vehicle":
            vehicle_id = device["id"]
            reward_coordinators = entry_data.setdefault(
                "vehicle_reward_coordinators", {}
            )
            if vehicle_id not in reward_coordinators:
                reward_coordinator = TibberVehicleRewardCoordinator(
                    hass,
                    api,
                    config_entry.data["home_id"],
                    vehicle_id,
                    config_entry=config_entry,
                )
                reward_coordinators[vehicle_id] = reward_coordinator
                # Not a first refresh: a vehicle whose charging data cannot be
                # read must not keep the rest of the integration from loading.
                await reward_coordinator.async_refresh()
            else:
                reward_coordinator = reward_coordinators[vehicle_id]

            sensors.append(
                VehicleGridRewardSensor(
                    reward_coordinator,
                    config_entry.entry_id,
                    device,
                    VEHICLE_GRID_REWARD_SENSOR_DESCRIPTION,
                )
            )
            if (
                "vehicle_devices" in entry_data
                and vehicle_id in entry_data["vehicle_devices"]
            ):
                vehicle_devices = entry_data["vehicle_devices"][vehicle_id]
                manager = _VehicleBatterySensorManager(
                    api,
                    config_entry.entry_id,
                    device,
                    vehicle_devices,
                    async_add_entities,
                )
                vehicle_devices.append(manager)

    # Daily Grid Rewards by kind of device, for the kinds this home has.
    device_kinds = {device.get("type") for device in flex_devices}
    history_descriptions = [
        description
        for description in GRID_REWARDS_HISTORY_SENSORS
        if description.kind in device_kinds
    ]
    if history_descriptions:
        history_coordinator = entry_data.get("grid_rewards_history_coordinator")
        if history_coordinator is None:
            history_coordinator = TibberGridRewardsHistoryCoordinator(
                hass, api, config_entry.data["home_id"], config_entry=config_entry
            )
            entry_data["grid_rewards_history_coordinator"] = history_coordinator
            config_entry.async_on_unload(
                async_track_time_change(
                    hass,
                    history_coordinator.async_handle_midnight,
                    hour=0,
                    minute=0,
                    second=0,
                )
            )
            # Not a first refresh: missing history must not keep the rest of
            # the integration from loading.
            await history_coordinator.async_refresh()
        sensors.extend(
            GridRewardsHistorySensor(
                history_coordinator, config_entry.entry_id, description
            )
            for description in history_descriptions
        )

    hass.data[DOMAIN][config_entry.entry_id]["grid_reward_devices"].extend(
        grid_reward_sensors
    )
    sensors.extend(grid_reward_sensors)
    async_add_entities(sensors)


class GridRewardSensor(SensorEntity):
    """Base class for Tibber Grid Reward sensors."""

    entity_description: SensorEntityDescription

    def __init__(self, api, entry_id, description: SensorEntityDescription):
        self.entity_description = description
        self._api = api
        self._entry_id = entry_id
        self._attributes = {}
        self._attr_unique_id = f"{self._entry_id}_{description.key}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._entry_id)},
            "name": "Tibber Grid Reward",
            "manufacturer": "Tibber",
        }

    @callback
    def update_data(self, data):
        _LOGGER.debug(
            "Updating grid reward sensor %s with data: %s", self.unique_id, data
        )
        self._attributes = data
        self._attr_native_value = self._get_state(data)
        if self.hass is not None:
            self.async_write_ha_state()

    def _get_state(self, data):
        """Get the state of the sensor."""
        if self.entity_description.key == "grid_reward_state":
            return data.get("state", {}).get("__typename")
        if self.entity_description.key == "grid_reward_reason":
            reasons = data.get("state", {}).get("reasons")
            if reasons:
                return ", ".join(reasons)
            return data.get("state", {}).get("reason")
        if self.entity_description.key == "grid_reward_current_month":
            self._attr_native_unit_of_measurement = data.get("rewardCurrency")
            return data.get("rewardCurrentMonth")
        return None


class GridRewardCurrentDaySensor(GridRewardSensor):
    """Representation of a Grid Reward Current Day Sensor."""

    def __init__(self, api, entry_id, tracker, description: SensorEntityDescription):
        """Initialize the sensor."""
        super().__init__(api, entry_id, description)
        self._tracker = tracker

    def _get_state(self, data):
        """Get the state of the sensor."""
        self._attr_native_unit_of_measurement = data.get("rewardCurrency")
        return round(self._tracker.daily_reward, 2)


class RewardSessionSensor(GridRewardSensor):
    """Representation of a reward session sensor."""

    def __init__(
        self, api, entry_id, session_tracker, description: SensorEntityDescription
    ):
        """Initialize the sensor."""
        super().__init__(api, entry_id, description)
        self._session_tracker = session_tracker

    def _get_state(self, data):
        """Get the state of the sensor."""
        if self.entity_description.key == "last_reward_session":
            last_session = self._session_tracker.last_session
            if last_session:
                self._attr_extra_state_attributes = {
                    "start_time": last_session["start_time"],
                    "end_time": last_session["end_time"],
                    "duration_minutes": last_session["duration_minutes"],
                    "reward": last_session["reward"],
                    "currency": data.get("rewardCurrency"),
                }
                return dt_util.parse_datetime(last_session["end_time"])
            return None
        if self.entity_description.key == "current_reward_session":
            self._attr_native_unit_of_measurement = data.get("rewardCurrency")
            return self._session_tracker.current_session_reward
        return None


class BatterySavingsSensor(
    CoordinatorEntity[TibberBatteryDataCoordinator], SensorEntity
):
    """Savings for one aggregation period of one battery."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        coordinator: TibberBatteryDataCoordinator,
        entry_id: str,
        device: dict[str, Any],
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_savings_{description.key.lower()}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    @property
    def native_value(self):
        """Return the savings value for this period."""
        if not self.coordinator.data or not self.coordinator.data.savings:
            return None
        item = self.coordinator.data.savings.get(self.entity_description.key)
        if not item:
            return None
        return item.get("value")

    @property
    def native_unit_of_measurement(self):
        """Return currency unit."""
        if not self.coordinator.data or not self.coordinator.data.savings:
            return None
        item = self.coordinator.data.savings.get(self.entity_description.key)
        if not item:
            return None
        return item.get("unit")


class BatteryValueItemSensor(
    CoordinatorEntity[TibberBatteryDataCoordinator], SensorEntity
):
    """One kind of battery value (earning savings) for one period."""

    entity_description: BatteryValueItemSensorEntityDescription

    def __init__(
        self,
        coordinator: TibberBatteryDataCoordinator,
        entry_id: str,
        device: dict[str, Any],
        description: BatteryValueItemSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_{description.key}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _get_item(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        value_items = self.coordinator.data.get("value_items") or {}
        period = value_items.get(self.entity_description.period) or {}
        return period.get(self.entity_description.kind)

    @property
    def native_value(self):
        """Return the value for this kind and period."""
        item = self._get_item()
        return item.get("value") if item else None

    @property
    def native_unit_of_measurement(self):
        """Return currency unit."""
        item = self._get_item()
        return item.get("unit") if item else None


class VehicleGridRewardSensor(
    CoordinatorEntity[TibberVehicleRewardCoordinator], SensorEntity
):
    """Grid Rewards of a vehicle's current or last charging session.

    The only Grid Rewards figure Tibber reports per vehicle; daily totals of
    all vehicles together are on the home device. The charging periods of the
    session are exposed as attributes.
    """

    # A long session has many periods; keep them out of the recorder.
    _unrecorded_attributes = frozenset({"periods"})

    def __init__(
        self,
        coordinator: TibberVehicleRewardCoordinator,
        entry_id: str,
        device: dict[str, Any],
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_{description.key}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _charging(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {}
        return self.coordinator.data.get("vehicle_charging") or {}

    @property
    def native_value(self):
        """Return the session's Grid Rewards as reported by Tibber."""
        return (self._charging().get("summary") or {}).get("gridRewards")

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return currency unit."""
        return self._charging().get("currency")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the session start and its charging periods."""
        charging = self._charging()
        periods = [
            {
                "start": period.get("startAt"),
                "end": period.get("stopAt"),
                "type": period.get("type"),
                "grid_reward": period.get("gridReward"),
            }
            for day in charging.get("days") or []
            if isinstance(day, dict)
            for period in day.get("periods") or []
            if isinstance(period, dict)
        ]
        return {
            "session_started_at": charging.get("sessionStartedAt"),
            "periods": periods,
        }


class GridRewardsHistorySensor(
    CoordinatorEntity[TibberGridRewardsHistoryCoordinator], SensorEntity
):
    """Grid Rewards of all batteries or all vehicles, today, this week or month.

    The daily amounts the Tibber app shows on its Grid Rewards screen, on the
    home device: Tibber reports them per kind of device, not per device.
    """

    entity_description: GridRewardsHistorySensorEntityDescription

    def __init__(
        self,
        coordinator: TibberGridRewardsHistoryCoordinator,
        entry_id: str,
        description: GridRewardsHistorySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._attr_unique_id = f"{entry_id}_{description.key}"
        self._attr_name = description.name

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._entry_id)},
            "name": "Tibber Grid Reward",
            "manufacturer": "Tibber",
        }

    def _history(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get("grid_rewards_history")

    @property
    def native_value(self) -> float | None:
        """Return the summed rewards for this kind of device and period."""
        return total_for_period(
            self._history(),
            self.entity_description.kind,
            self.entity_description.period,
            dt_util.now().date(),
        )

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return currency unit."""
        return (self._history() or {}).get("currency")


class BatteryActivitySensor(
    CoordinatorEntity[TibberBatteryDataCoordinator], SensorEntity
):
    """Why the battery is doing what it is doing right now.

    Tibber labels each activity interval with a reason, which distinguishes
    grid rewards from price arbitrage, solar charging and fuse protection —
    something that cannot be told apart from the inverter side.
    """

    entity_description: SensorEntityDescription

    def __init__(
        self,
        coordinator: TibberBatteryDataCoordinator,
        entry_id: str,
        device: dict[str, Any],
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_{description.key}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _get_current_interval(self) -> dict[str, Any] | None:
        if not self.coordinator.data or not self.coordinator.data.activity:
            return None
        items = self.coordinator.data.activity
        if not items:
            return None
        return next((i for i in items if not i.get("to")), items[-1])

    @property
    def native_value(self) -> str | None:
        """Return snake_case reason state."""
        current = self._get_current_interval()
        if not current:
            return None
        reason = (current.get("reason") or {}).get("__typename")
        return _reason_to_state(reason)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return raw reason, secondary reason, and start timestamp."""
        current = self._get_current_interval()
        if not current:
            return {}
        reason = (current.get("reason") or {}).get("__typename")
        secondary = (current.get("secondaryReason") or {}).get("__typename")
        return {
            "reason_raw": reason,
            "secondary_reason": _reason_to_state(secondary),
            "since": current.get("from"),
        }


class BatteryPlannedActivitySensor(
    CoordinatorEntity[TibberBatteryDataCoordinator], SensorEntity
):
    """When the battery next plans to charge or discharge.

    The state is the start of the next planned event, so it can be used in
    automations directly. The full quarter-hourly plan is exposed as an
    attribute for charting.
    """

    entity_description: SensorEntityDescription

    def __init__(
        self,
        coordinator: TibberBatteryDataCoordinator,
        entry_id: str,
        device: dict[str, Any],
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_{description.key}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _get_forecast(self) -> list[dict[str, Any]]:
        if not self.coordinator.data or not self.coordinator.data.planned:
            return []
        return [p for p in self.coordinator.data.planned if p.get("kind") == "FORECAST"]

    def _get_next_event(self) -> dict[str, Any] | None:
        forecast = self._get_forecast()
        return next(
            (
                p
                for p in forecast
                if (p.get("charged") or 0) >= PLANNED_POWER_THRESHOLD_W
                or (p.get("discharged") or 0) >= PLANNED_POWER_THRESHOLD_W
            ),
            None,
        )

    @property
    def native_value(self):
        nxt = self._get_next_event()
        if not nxt or not nxt.get("time"):
            return None
        return dt_util.parse_datetime(nxt["time"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        nxt = self._get_next_event()
        forecast = self._get_forecast()
        return {
            "next_action": (
                None
                if not nxt
                else "charge"
                if (nxt.get("charged") or 0) >= PLANNED_POWER_THRESHOLD_W
                else "discharge"
            ),
            "next_power_w": (
                None
                if not nxt
                else (nxt.get("charged") or 0) or (nxt.get("discharged") or 0)
            ),
            "forecast": [
                {
                    "time": p.get("time"),
                    "charged": p.get("charged"),
                    "discharged": p.get("discharged"),
                    "state_of_charge": (
                        None
                        if p.get("state_of_charge") is None
                        else round(p["state_of_charge"], 1)
                    ),
                }
                for p in forecast
            ],
        }


class FlexDeviceSensor(SensorEntity):
    """Base class for Flex Device sensors."""

    entity_description: SensorEntityDescription

    def __init__(self, api, entry_id, device, description: SensorEntityDescription):
        self.entity_description = description
        self._api = api
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_type = device["type"]
        self._device_name = device.get("name", self._device_id)
        self._attributes = {}
        self._attr_unique_id = f"{self._device_id}_{description.key}"
        self._attr_name = f"{self._device_name} {description.name}"

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for flex device."""
        if self.entity_description.key in ("state", "grid_reward_reason"):
            state_data = self._attributes.get("state") or {}
            attrs: dict[str, Any] = {}
            if "__typename" in state_data:
                attrs["state"] = state_data["__typename"]
            if "kind" in state_data and state_data["kind"] is not None:
                attrs["kind"] = state_data["kind"]
            if "reason" in state_data and state_data["reason"] is not None:
                attrs["reason"] = state_data["reason"]
            if "reasons" in state_data and state_data["reasons"] is not None:
                attrs["reasons"] = state_data["reasons"]
            return attrs
        return {}

    @callback
    def update_data(self, data):
        _LOGGER.debug(
            "Updating flex device sensor %s with data: %s", self.unique_id, data
        )
        # Each snapshot replaces the previous status, including absent devices.
        self._attributes = {}
        self._attr_native_value = None
        flex_devices = data.get("flexDevices") or []
        device_id_key = "vehicleId" if self._device_type == "vehicle" else "batteryId"
        for device in flex_devices:
            dev_id = (
                device.get(device_id_key)
                or device.get("vehicleId")
                or device.get("batteryId")
            )
            if dev_id == self._device_id:
                self._attributes = device
                self._attr_native_value = self._get_state(device)
                break
        if self.hass is not None:
            self.async_write_ha_state()

    def _get_state(self, data):
        """Get the state of the sensor."""
        if self.entity_description.key == "state":
            return data.get("state", {}).get("__typename")
        if self.entity_description.key == "grid_reward_reason":
            state_data = data.get("state", {})
            typename = state_data.get("__typename")
            if typename == "GridRewardDelivering":
                return state_data.get("reason")
            if typename == "GridRewardUnavailable":
                reasons = state_data.get("reasons")
                if isinstance(reasons, list) and reasons:
                    return ", ".join(reasons)
                return None
            if typename == "GridRewardAvailable":
                return state_data.get("kind")
            return None
        if self.entity_description.key == "connectivity":
            if self._device_type == "vehicle":
                is_plugged_in = data.get("isPluggedIn")
                self._attr_icon = (
                    "mdi:car-electric" if is_plugged_in else "mdi:car-electric-outline"
                )
                return "Plugged In" if is_plugged_in else "Unplugged"
            self._attr_icon = "mdi:battery"
            return "Online"  # Placeholder for battery
        return None


class PriceSensor(SensorEntity):
    """Representation of a Tibber price sensor."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        public_api: TibberPublicAPI,
        home_id: str,
        entry_id: str,
        description: SensorEntityDescription,
    ):
        """Initialize the sensor."""
        self.entity_description = description
        self._public_api = public_api
        self._home_id = home_id
        self._entry_id = entry_id
        self._attr_unique_id = f"{self._entry_id}_{description.key}"
        self._attr_extra_state_attributes = {}

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._entry_id)},
            "name": "Tibber Grid Reward",
            "manufacturer": "Tibber",
        }

    async def async_update(self) -> None:
        """Fetch new state data for the sensor."""
        price_info = await self._public_api.get_price_info(self._home_id)
        if not price_info:
            return

        now = dt_util.now()
        current_hour = now.replace(minute=0, second=0, microsecond=0)

        today_prices_data = price_info.get("today", [])
        tomorrow_prices_data = price_info.get("tomorrow", [])
        all_prices_data = today_prices_data + tomorrow_prices_data

        def is_current_hour(price_dict):
            starts_at_str = price_dict.get("startsAt")
            if not starts_at_str:
                return False
            dt = dt_util.parse_datetime(starts_at_str)
            if not dt:
                return False
            return dt == current_hour

        current_price = next((p for p in all_prices_data if is_current_hour(p)), None)

        if current_price:
            self._attr_native_value = current_price.get("total")
            if "currency" in current_price:
                self._attr_native_unit_of_measurement = (
                    f"{current_price['currency']}/{UnitOfEnergy.KILO_WATT_HOUR}"
                )

        all_prices = [p["total"] for p in all_prices_data if p.get("total") is not None]

        def get_price_rating(price, prices):
            if not prices or price is None:
                return None

            p_count = len(prices)
            if p_count == 0 or len(set(prices)) == 1:
                return "Normal"

            lower_prices = sum(1 for p in prices if p < price)
            percentile = lower_prices / p_count

            if percentile < 0.33:
                return "Low"
            if percentile < 0.66:
                return "Moderate"
            return "High"

        today_prices_total = [p.get("total") for p in today_prices_data]
        tomorrow_prices_total = [p.get("total") for p in tomorrow_prices_data]

        self._attr_extra_state_attributes = {
            "last_update": now.isoformat(),
            "today": ", ".join(map(str, today_prices_total)),
            "today_raw": [
                {
                    "time": p.get("startsAt"),
                    "price": p.get("total"),
                    "rating": get_price_rating(p.get("total"), all_prices),
                }
                for p in today_prices_data
            ],
            "tomorrow": ", ".join(map(str, tomorrow_prices_total))
            if tomorrow_prices_total
            else None,
            "tomorrow_raw": [
                {
                    "time": p.get("startsAt"),
                    "price": p.get("total"),
                    "rating": get_price_rating(p.get("total"), all_prices),
                }
                for p in tomorrow_prices_data
            ]
            if tomorrow_prices_data
            else None,
            "tomorrow_valid": bool(tomorrow_prices_data),
        }


class _VehicleBatterySensorManager:
    """Decides, from the first vehicleState update, whether a
    VehicleBatterySensor should be created for this vehicle at all.

    This sensor only makes sense for "online" (API-connected, e.g. Tesla)
    vehicles, which report real telemetry via battery.level. "Offline"
    vehicles (tracked manually, e.g. Nissan Leaf, Renault 5 E-TECH) instead
    get number.py's settable BatteryLevelEntity for the same physical
    quantity — creating both here would give a user two differently-behaved
    "Battery Level" entities per offline vehicle. So this sensor is only
    created once a vehicle's first update confirms isAlive is True; offline
    vehicles never get it.

    A vehicle's online/offline kind isn't known at platform-setup time — it
    only arrives asynchronously with the first vehicleState update — so,
    mirroring number.py's _BatteryLevelEntityManager, this sits in the same
    per-vehicle `vehicle_devices` dispatch list and removes itself once
    resolved either way.
    """

    def __init__(self, api, entry_id, device, vehicle_devices, async_add_entities):
        self._api = api
        self._entry_id = entry_id
        self._device = device
        self._vehicle_devices = vehicle_devices
        self._async_add_entities = async_add_entities
        self._resolved = False

    @callback
    def update_data(self, data: dict) -> None:
        """Resolve, at most once, whether this vehicle gets the sensor."""
        if self._resolved:
            return

        is_alive = data.get("isAlive")
        if is_alive is None:
            # Kind not yet known from this payload; wait for a later one.
            return

        self._resolved = True
        if self in self._vehicle_devices:
            self._vehicle_devices.remove(self)

        if is_alive is True:
            _LOGGER.debug(
                "Vehicle %s confirmed online; adding its battery level sensor",
                self._device["id"],
            )
            entity = VehicleBatterySensor(self._api, self._entry_id, self._device, data)
            self._vehicle_devices.append(entity)
            self._async_add_entities([entity])
        else:
            _LOGGER.debug(
                "Vehicle %s confirmed offline; battery level sensor is not "
                "applicable (see number.py's BatteryLevelEntity instead)",
                self._device["id"],
            )


class VehicleBatterySensor(SensorEntity):
    """Representation of a vehicle battery level sensor.

    Only ever created by _VehicleBatterySensorManager once a vehicle's
    first update has confirmed isAlive is True, so it applies for as long
    as it exists.
    """

    entity_description = VEHICLE_BATTERY_SENSOR_DESCRIPTION

    def __init__(self, api, entry_id: str, device: dict, data: dict):
        """Initialize the vehicle battery sensor, populated from the data that confirmed it."""
        self._api = api
        self._entry_id = entry_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_unique_id = f"{self._device_id}_battery_level"
        self._attr_name = f"{self._device_name} Battery Level"
        self._apply_data(data)

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _apply_data(self, data: dict) -> None:
        """Parse battery.level out of an update, handling it being absent."""
        battery = data.get("battery")
        level = battery.get("level") if isinstance(battery, dict) else None
        if level is None:
            self._attr_native_value = None
            return
        try:
            self._attr_native_value = int(level)
        except (ValueError, TypeError):
            self._attr_native_value = level

    @callback
    def update_data(self, data: dict) -> None:
        """Update entity with vehicle state data."""
        if self.hass is None:
            # async_add_entities() (called by the manager that created us)
            # registers this entity with hass as a background task rather
            # than synchronously, so a vehicleState update can land here
            # before that finishes. __init__ already applied the data that
            # triggered creation; skip until we're actually attached, the
            # next update will catch up.
            _LOGGER.debug(
                "Skipping battery level sensor update for vehicle %s: not yet attached to hass",
                self._device_id,
            )
            return

        _LOGGER.debug(
            "Updating vehicle battery sensor %s with data: %s", self.unique_id, data
        )
        self._apply_data(data)
        self.async_write_ha_state()
