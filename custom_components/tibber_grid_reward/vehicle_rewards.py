"""Grid Rewards earned per vehicle.

Tibber reports a vehicle's Grid Rewards only for its current (or last)
charging session: ``vehicle.charging.summary.gridRewards``, with the charging
periods in ``vehicle.charging.days[].periods[]``.

For today's total, the rewards of periods that started today are kept per
session in a small store, so a session that ended earlier today still counts
after Tibber has replaced it with a new one.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .client import TibberAPI
from .coordinator import TibberBlockData, TibberQueryDataCoordinator
from .query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
    GraphQLQueryBlock,
    GraphQLQueryComposer,
)

STORAGE_VERSION = 1
STORAGE_KEY_PREFIX = "tibber_grid_reward_vehicle_today"
SAVE_DELAY_SECONDS = 10


class VehicleChargingBlock(GraphQLQueryBlock):
    """Query block for a vehicle's charging periods and their Grid Rewards."""

    name = "vehicle_charging"
    root_field = "me"

    def get_variable_definitions(self) -> dict[str, str]:
        return {"$vehicleId": "String!"}

    def get_variables(
        self, now: datetime, home_id: str, device_id: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        return {"vehicleId": device_id}

    def get_query_fragment(self) -> str:
        return """vehicle(id: $vehicleId) {
  charging {
    sessionStartedAt
    currency
    days {
      date
      periods {
        startAt
        stopAt
        type
        gridReward
      }
    }
    summary {
      gridRewards
    }
  }
}"""

    def parse_response(self, root_data: dict[str, Any]) -> dict[str, Any]:
        vehicle = root_data.get("vehicle") or {}
        charging = vehicle.get("charging") if isinstance(vehicle, dict) else None
        return charging if isinstance(charging, dict) else {}


GLOBAL_QUERY_BLOCK_REGISTRY.register(VehicleChargingBlock, "vehicle_charging")


def create_vehicle_charging_composer() -> GraphQLQueryComposer:
    """Return a composer for a vehicle's charging periods."""
    return GraphQLQueryComposer(
        blocks=[VehicleChargingBlock()],
        operation_name="GetVehicleCharging",
        root_field="me",
    )


def _session_key(charging: dict[str, Any]) -> str | None:
    """Identify a charging session by its start time."""
    if charging.get("sessionStartedAt"):
        return str(charging["sessionStartedAt"])
    for day in charging.get("days") or []:
        for period in (day or {}).get("periods") or []:
            if (period or {}).get("startAt"):
                return str(period["startAt"])
    return None


def rewards_started_on(charging: dict[str, Any], day: date) -> float:
    """Sum the Grid Rewards of the periods that started on a local day."""
    total = 0.0
    for charging_day in charging.get("days") or []:
        if not isinstance(charging_day, dict):
            continue
        for period in charging_day.get("periods") or []:
            if not isinstance(period, dict) or period.get("gridReward") is None:
                continue
            started = dt_util.parse_datetime(period.get("startAt") or "")
            if started is None or dt_util.as_local(started).date() != day:
                continue
            try:
                total += float(period["gridReward"])
            except (TypeError, ValueError):
                continue
    return round(total, 6)


class VehicleTodayRewards:
    """Today's Grid Rewards of one vehicle, per charging session, persisted.

    Each update replaces the amount of the session it describes, so periods
    that Tibber splits, merges or revises are never counted twice. Everything
    is dropped when the local date changes.
    """

    def __init__(self, hass: HomeAssistant, vehicle_id: str) -> None:
        self._store: Store = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{vehicle_id}"
        )
        self._date: str | None = None
        self._sessions: dict[str, float] = {}
        self.currency: str | None = None

    async def async_load(self) -> None:
        """Load today's amounts from storage."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        if isinstance(stored.get("currency"), str):
            self.currency = stored["currency"]
        sessions = stored.get("sessions")
        if isinstance(stored.get("date"), str) and isinstance(sessions, dict):
            try:
                self._sessions = {str(k): float(v) for k, v in sessions.items()}
            except (TypeError, ValueError):
                return
            self._date = stored["date"]

    def _data_to_save(self) -> dict[str, Any]:
        return {
            "date": self._date,
            "sessions": self._sessions,
            "currency": self.currency,
        }

    def update(self, charging: dict[str, Any] | None) -> bool:
        """Record a charging snapshot; return whether anything changed."""
        today = dt_util.now().date()
        changed = False
        if self._date != today.isoformat():
            self._date = today.isoformat()
            self._sessions = {}
            changed = True
        if charging and charging.get("currency") not in (None, self.currency):
            self.currency = charging["currency"]
            changed = True

        session = _session_key(charging) if charging else None
        if session:
            amount = rewards_started_on(charging, today)
            if amount and self._sessions.get(session) != amount:
                self._sessions[session] = amount
                changed = True

        if changed:
            self._store.async_delay_save(self._data_to_save, SAVE_DELAY_SECONDS)
        return changed

    @property
    def total(self) -> float:
        """Return today's Grid Rewards, or 0 once the stored day has passed."""
        if self._date != dt_util.now().date().isoformat():
            return 0.0
        return round(sum(self._sessions.values()), 4)


class TibberVehicleRewardCoordinator(TibberQueryDataCoordinator):
    """Poll a vehicle's charging session and keep today's rewards current."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: TibberAPI,
        home_id: str,
        vehicle_id: str,
        today: VehicleTodayRewards,
        *,
        config_entry: Any = None,
    ) -> None:
        super().__init__(
            hass,
            api,
            home_id,
            device_id=vehicle_id,
            composer=create_vehicle_charging_composer(),
            name=f"Tibber Vehicle {vehicle_id}",
            config_entry=config_entry,
        )
        self.today = today
        # Today's total depends on the date as well as on the data: notify the
        # sensors after every poll so it returns to 0 after midnight.
        self.always_update = True

    async def _async_update_data(self) -> TibberBlockData:
        data = await super()._async_update_data()
        self.today.update(data.get("vehicle_charging"))
        return data
