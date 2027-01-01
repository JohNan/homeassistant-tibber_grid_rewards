"""Platform for switch integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import (
    TibberBlockData,
    TibberQueryDataCoordinator,
    get_or_create_battery_coordinator,
)

_LOGGER = logging.getLogger(__name__)

# Tibber reports smart control as an operation mode rather than a boolean:
# SMART_EARNINGS when it is steering the battery, BASIC when it is not.
SMART_CONTROL_MODE = "SMART_EARNINGS"
MANUAL_CONTROL_MODE = "BASIC"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switch platform."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    api = entry_data["api"]
    flex_devices = entry_data["flex_devices"]

    entities = []
    for device in flex_devices:
        if device.get("type") == "vehicle":
            vehicle_id = device["id"]
            entity = SmartChargingSwitch(
                api,
                config_entry.entry_id,
                device,
                config_entry.data["home_id"],
            )
            entities.append(entity)
            entry_data["grid_reward_devices"].append(entity)
            entry_data["vehicle_devices"][vehicle_id].append(entity)
        elif device.get("type") == "battery":
            # __init__ has already run the coordinator's first refresh.
            coordinator = get_or_create_battery_coordinator(
                hass,
                entry_data,
                api,
                config_entry.data["home_id"],
                device["id"],
                config_entry=config_entry,
            )
            entities.append(
                BatterySmartControlSwitch(
                    api,
                    coordinator,
                    config_entry.entry_id,
                    device,
                    config_entry.data["home_id"],
                )
            )

    async_add_entities(entities)


class SmartChargingSwitch(SwitchEntity):
    """Representation of a Smart Charging switch entity."""

    def __init__(self, api, entry_id: str, device: dict[str, Any], home_id: str):
        """Initialize the switch entity."""
        self._api = api
        self._entry_id = entry_id
        self._home_id = home_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_name = f"{self._device_name} Smart Charging"
        self._attr_unique_id = f"{self._device_id}_smart_charging_switch"
        self._attr_icon = "mdi:ev-station"
        self._attr_is_on = None

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    @callback
    def update_data(self, data: dict[str, Any]) -> None:
        """Update the entity from grid reward or vehicle state data."""
        _LOGGER.debug(
            "Updating SmartChargingSwitch for %s with data: %s", self.entity_id, data
        )

        # Check gridRewardStatus update
        flex_devices = data.get("flexDevices", [])
        for dev in flex_devices:
            if (
                dev.get("vehicleId") == self._device_id
                and "isSmartChargingEnabled" in dev
            ):
                self._attr_is_on = dev["isSmartChargingEnabled"]
                self._write_state()
                return

        # Check vehicleState update (userSettings)
        user_settings = data.get("userSettings", [])
        for setting in user_settings:
            if setting.get("key") in (
                "online.vehicle.smartCharging.isEnabled",
                "offline.vehicle.smartCharging.isEnabled",
                "online.vehicle.smartCharging.enabled",
            ):
                val = setting.get("value")
                if isinstance(val, bool):
                    self._attr_is_on = val
                elif isinstance(val, str):
                    self._attr_is_on = val.lower() == "true"
                self._write_state()
                return

        # Check vehicleState update (smartChargingStatus)
        if "smartChargingStatus" in data:
            status = data.get("smartChargingStatus")
            if status is not None:
                if isinstance(status, bool):
                    self._attr_is_on = status
                elif isinstance(status, str):
                    self._attr_is_on = status.lower() in (
                        "enabled",
                        "active",
                        "true",
                        "on",
                        "suspended",
                    )
                self._write_state()

    def _write_state(self) -> None:
        """Write state, unless the entity is disabled and so never added.

        Disabled entities still receive updates. Raising here would stop the
        update from reaching the entities after this one.
        """
        if self.hass is not None:
            self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the smart charging switch on."""
        _LOGGER.debug("Turning on Smart Charging for %s", self.entity_id)
        await self._api.set_smart_charging_enabled(
            home_id=self._home_id,
            vehicle_id=self._device_id,
            enabled=True,
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the smart charging switch off."""
        _LOGGER.debug("Turning off Smart Charging for %s", self.entity_id)
        await self._api.set_smart_charging_enabled(
            home_id=self._home_id,
            vehicle_id=self._device_id,
            enabled=False,
        )
        self._attr_is_on = False
        self.async_write_ha_state()


class BatterySmartControlSwitch(
    CoordinatorEntity[TibberQueryDataCoordinator], SwitchEntity
):
    """Tibber's smart control of a home battery.

    On, Tibber optimises charging and discharging against electricity
    prices, solar production and the grid's needs. Off, the battery is
    left alone. This is the same toggle as "Smartstyrning" in the app.
    """

    def __init__(
        self,
        api,
        coordinator: TibberQueryDataCoordinator,
        entry_id: str,
        device: dict[str, Any],
        home_id: str,
    ) -> None:
        """Initialize the switch entity."""
        super().__init__(coordinator)
        self._api = api
        self._entry_id = entry_id
        self._home_id = home_id
        self._device_id = device["id"]
        self._device_name = device.get("name", self._device_id)
        self._attr_name = f"{self._device_name} Smart Control"
        self._attr_unique_id = f"{self._device_id}_smart_control_switch"
        self._attr_icon = "mdi:home-battery"

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tibber",
        }

    def _operation_mode(self) -> dict[str, Any]:
        """Return the operation_mode block of the coordinator's data."""
        data = self.coordinator.data
        if not data:
            return {}
        return data.get("operation_mode") or {}

    @property
    def is_on(self) -> bool | None:
        """Return whether Tibber is currently steering the battery."""
        mode = self._operation_mode().get("current")
        if mode is None:
            return None
        return mode == SMART_CONTROL_MODE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose Tibber's operation mode and the modes the battery supports."""
        operation_mode = self._operation_mode()
        return {
            "operation_mode": operation_mode.get("current"),
            "supported_operation_modes": operation_mode.get("supported", []),
        }

    async def _async_set_smart_control(self, enabled: bool) -> None:
        """Send the mutation and push the confirmed mode into the coordinator.

        The mode goes into the shared data rather than into the entity, so it
        shows at once and the next poll, compared against it, either confirms
        it or corrects it.
        """
        mode = await self._api.set_battery_smart_control(
            home_id=self._home_id,
            battery_id=self._device_id,
            enabled=enabled,
        )
        mode = mode or (SMART_CONTROL_MODE if enabled else MANUAL_CONTROL_MODE)
        self.coordinator.async_set_updated_data(
            TibberBlockData(
                self.coordinator.data,
                operation_mode={**self._operation_mode(), "current": mode},
            )
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Hand control of the battery to Tibber."""
        _LOGGER.debug("Turning on Smart Control for %s", self.entity_id)
        await self._async_set_smart_control(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop Tibber from steering the battery."""
        _LOGGER.debug("Turning off Smart Control for %s", self.entity_id)
        await self._async_set_smart_control(False)
