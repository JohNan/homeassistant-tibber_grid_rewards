"""Reward session tracker for Tibber Grid Reward."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = "tibber_grid_reward_session_tracker"


class RewardSessionTracker:
    """Class to track reward sessions."""

    def __init__(self, hass: HomeAssistant):
        """Initialize the tracker."""
        self._hass = hass
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] = {
            "active_session": None,
            "completed_sessions": [],
        }

    async def async_load(self):
        """Load data from store."""
        stored_data = await self._store.async_load()
        if stored_data:
            self._data = stored_data
            self._data.setdefault("completed_sessions", [])

    def _accumulate_reward(
        self,
        active_session: dict[str, Any],
        current_monthly_reward: float | None,
    ) -> bool:
        """Accumulate reward delta into the active session.

        Returns True when persistent state changed significantly (initial
        baseline anchor or month rollover) and should be saved.
        """
        if current_monthly_reward is None:
            return False

        last_reward = active_session.get("last_reward")
        accumulated = active_session.get("accumulated_reward", 0.0)

        if last_reward is None:
            # Anchor sessions started when rewardCurrentMonth was missing,
            # or legacy v1 stored active sessions containing only daily reward_at_start.
            active_session["last_reward"] = current_monthly_reward
            active_session["accumulated_reward"] = accumulated
            return True

        if current_monthly_reward < last_reward:
            _LOGGER.debug(
                "Month rollover detected during active reward session "
                "(last=%s, current=%s).",
                last_reward,
                current_monthly_reward,
            )
            accumulated += max(0.0, current_monthly_reward)
            active_session["accumulated_reward"] = accumulated
            active_session["last_reward"] = current_monthly_reward
            return True

        accumulated += current_monthly_reward - last_reward
        active_session["accumulated_reward"] = accumulated
        active_session["last_reward"] = current_monthly_reward
        return False

    def update_state(
        self,
        new_state: str | None,
        current_monthly_reward: float | None,
    ) -> None:
        """Update the session state using the monthly reward counter."""
        active_session = self._data.get("active_session")
        is_delivering = new_state == "GridRewardDelivering"

        if is_delivering and not active_session:
            # Start of a new session
            _LOGGER.debug("Starting new reward session.")
            self._data["active_session"] = {
                "start_time": dt_util.utcnow().isoformat(),
                "last_reward": current_monthly_reward,
                "accumulated_reward": 0.0,
            }
            self._hass.async_create_task(self._store.async_save(self._data))
            return

        if not active_session:
            return

        should_save = self._accumulate_reward(active_session, current_monthly_reward)

        if not is_delivering:
            # End of a session
            _LOGGER.debug("Ending reward session.")
            end_time = dt_util.utcnow()
            raw_start = active_session.get("start_time")
            start_time = (
                dt_util.parse_datetime(raw_start)
                if isinstance(raw_start, str)
                else None
            )
            if start_time is None:
                start_time = end_time
            duration = end_time - start_time
            reward = active_session.get("accumulated_reward", 0.0)

            completed_session = {
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "duration_minutes": round(duration.total_seconds() / 60, 2),
                "reward": round(reward, 4),
            }
            self._data.setdefault("completed_sessions", []).append(completed_session)
            self._data["active_session"] = None
            self._hass.async_create_task(self._store.async_save(self._data))
        elif should_save:
            self._hass.async_create_task(self._store.async_save(self._data))

    @property
    def last_session(self):
        """Return the last completed session."""
        completed_sessions = self._data.get("completed_sessions", [])
        if completed_sessions:
            return completed_sessions[-1]
        return None

    @property
    def current_session_reward(self) -> float:
        """Return the reward for the current active session."""
        active_session = self._data.get("active_session")
        if not active_session:
            return 0.0

        return round(active_session.get("accumulated_reward", 0.0), 4)
