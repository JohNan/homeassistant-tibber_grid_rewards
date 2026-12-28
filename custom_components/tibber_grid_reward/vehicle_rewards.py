"""Grid Rewards of a vehicle's current or last charging session.

Tibber reports a vehicle's Grid Rewards only for its current (or last)
charging session: ``vehicle.charging.summary.gridRewards``, with the charging
periods in ``vehicle.charging.days[].periods[]``. Daily totals for all
vehicles together come from grid_rewards_history.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant

from .client import TibberAPI
from .coordinator import TibberQueryDataCoordinator
from .query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
    GraphQLQueryBlock,
    GraphQLQueryComposer,
)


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


class TibberVehicleRewardCoordinator(TibberQueryDataCoordinator):
    """Poll a vehicle's current or last charging session."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: TibberAPI,
        home_id: str,
        vehicle_id: str,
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
