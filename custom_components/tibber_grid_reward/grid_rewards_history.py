"""Grid Rewards per day, split into battery and vehicle rewards.

The Tibber app's Grid Rewards screen reads ``home.gridRewardsHistoryPeriod``.
With the ``monthly`` resolution it returns, for one month, a chart item per
day with ``batteryRewards``, ``vehicleRewards`` and ``totalReward``, updated
during the day. It reports per kind of device for the whole home, not per
device.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .client import TibberAPI
from .const import DOMAIN
from .coordinator import TibberQueryDataCoordinator
from .query_blocks import (
    GLOBAL_QUERY_BLOCK_REGISTRY,
    GraphQLQueryBlock,
    GraphQLQueryComposer,
)

REWARD_KINDS = {
    "battery": "batteryRewards",
    "vehicle": "vehicleRewards",
    "total": "totalReward",
}


def _utc_string(moment: datetime) -> str:
    """Format a moment the way the Tibber app sends it: UTC with a Z."""
    return dt_util.as_utc(moment).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month_start(day: date) -> datetime:
    """Return local midnight on the first day of the month of a date."""
    return dt_util.start_of_local_day(day.replace(day=1))


def _next_month_start(day: date) -> datetime:
    """Return local midnight on the first day of the next month."""
    return _month_start((day.replace(day=28) + timedelta(days=4)).replace(day=1))


class GridRewardsHistoryBlock(GraphQLQueryBlock):
    """Daily Grid Rewards of the current month, by kind of device.

    When this week started in the previous month, that month is requested as
    well (with an @include directive), so that the week total is complete.
    """

    name = "grid_rewards_history"
    root_field = "me.home"

    def get_variable_definitions(self) -> dict[str, str]:
        return {
            "$grMonthFrom": "String!",
            "$grMonthTo": "String!",
            "$grPreviousFrom": "String!",
            "$grWeekInPreviousMonth": "Boolean!",
        }

    def get_variables(
        self, now: datetime, home_id: str, device_id: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        today = dt_util.as_local(now).date()
        month_start = _month_start(today)
        previous_start = _month_start(month_start.date() - timedelta(days=1))
        week_start = today - timedelta(days=today.weekday())
        return {
            "grMonthFrom": _utc_string(month_start),
            "grMonthTo": _utc_string(_next_month_start(today)),
            "grPreviousFrom": _utc_string(previous_start),
            "grWeekInPreviousMonth": week_start < month_start.date(),
        }

    def get_query_fragment(self) -> str:
        items = "from to batteryRewards vehicleRewards totalReward"
        return f"""gridRewardsHistoryPeriod(from: $grMonthFrom, to: $grMonthTo, resolution: monthly) {{
  from
  to
  currency
  chart {{
    items {{
      {items}
    }}
  }}
}}
gridRewardsPreviousMonth: gridRewardsHistoryPeriod(from: $grPreviousFrom, to: $grMonthFrom, resolution: monthly) @include(if: $grWeekInPreviousMonth) {{
  chart {{
    items {{
      {items}
    }}
  }}
}}"""

    def parse_response(self, root_data: dict[str, Any]) -> dict[str, Any]:
        current = root_data.get("gridRewardsHistoryPeriod")
        if not isinstance(current, dict):
            return {}
        days: dict[str, dict[str, float]] = {}
        for period in (root_data.get("gridRewardsPreviousMonth"), current):
            if not isinstance(period, dict):
                continue
            for item in (period.get("chart") or {}).get("items") or []:
                if not isinstance(item, dict) or not isinstance(item.get("from"), str):
                    continue
                started = dt_util.parse_datetime(item["from"])
                if started is None:
                    continue
                days[dt_util.as_local(started).date().isoformat()] = {
                    kind: _amount(item.get(field))
                    for kind, field in REWARD_KINDS.items()
                }
        return {
            "from": current.get("from"),
            "to": current.get("to"),
            "currency": current.get("currency"),
            "days": days,
        }


def _amount(value: Any) -> float:
    """Return a reward amount; Tibber reports a day without rewards as null."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


GLOBAL_QUERY_BLOCK_REGISTRY.register(GridRewardsHistoryBlock, "grid_rewards_history")


def create_grid_rewards_history_composer() -> GraphQLQueryComposer:
    """Return a composer for the home's daily Grid Rewards."""
    return GraphQLQueryComposer(
        blocks=[GridRewardsHistoryBlock()],
        operation_name="GetGridRewardsHistory",
        root_field="me.home",
    )


def total_for_period(
    history: dict[str, Any] | None, kind: str, period: str, today: date
) -> float | None:
    """Sum one kind of reward for TODAY, WEEK (from Monday) or MONTH.

    Returns None when the data does not cover today, such as just after a new
    month starts and before the next poll.
    """
    if not history:
        return None
    covered = _covered_dates(history)
    if covered is None or not covered[0] <= today < covered[1]:
        return None
    if period == "TODAY":
        start = today
    elif period == "WEEK":
        start = today - timedelta(days=today.weekday())
    elif period == "MONTH":
        start = today.replace(day=1)
    else:
        raise ValueError(f"Unknown period {period}")
    first, last = start.isoformat(), today.isoformat()
    return round(
        sum(
            amounts.get(kind, 0.0)
            for day, amounts in (history.get("days") or {}).items()
            if first <= day <= last
        ),
        4,
    )


def _covered_dates(history: dict[str, Any]) -> tuple[date, date] | None:
    """Return the local dates the current period runs from and until."""
    start_value = history.get("from")
    end_value = history.get("to")
    if not isinstance(start_value, str) or not isinstance(end_value, str):
        return None
    start = dt_util.parse_datetime(start_value)
    end = dt_util.parse_datetime(end_value)
    if start is None or end is None:
        return None
    return dt_util.as_local(start).date(), dt_util.as_local(end).date()


class TibberGridRewardsHistoryCoordinator(TibberQueryDataCoordinator):
    """Poll the home's daily Grid Rewards, by kind of device."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: TibberAPI,
        home_id: str,
        *,
        config_entry: Any = None,
    ) -> None:
        super().__init__(
            hass,
            api,
            home_id,
            composer=create_grid_rewards_history_composer(),
            name=f"Tibber Grid Rewards History {home_id}",
            config_entry=config_entry,
        )

    @callback
    def async_handle_midnight(self, now: datetime) -> None:
        """Start the new day right away, then fetch its data.

        The sensors derive today, this week and this month from the date, so
        they are written again at once; the refresh brings the new month's
        data on the first of the month.
        """
        self.async_update_listeners()
        if self.config_entry is not None:
            # Cancelled with the config entry, like the refreshes in __init__.
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_request_refresh(),
                name=f"{DOMAIN} grid rewards history refresh",
            )
        else:
            self.hass.async_create_task(self.async_request_refresh(), eager_start=True)
