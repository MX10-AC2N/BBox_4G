"""Recurring Wi-Fi quiet hours for a Bbox router."""

from __future__ import annotations

import logging
from datetime import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change

from .bbox_api import BboxError

_LOGGER = logging.getLogger(__name__)

DEFAULT_OFF_TIME = "23:00"
DEFAULT_ON_TIME = "06:30"
DEFAULT_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class WifiSchedule:
    """Apply a recurring night-off / morning-2.4-GHz-only schedule."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._cancel: Any = None
        self._last_target: tuple[bool, bool] | None = None
        self._running = False
        self._applying = False

    @property
    def config(self) -> dict[str, Any]:
        options = self.entry.options or {}
        return {
            "enabled": bool(options.get("wifi_schedule_enabled", False)),
            "off_time": str(options.get("wifi_schedule_off", DEFAULT_OFF_TIME)),
            "on_time": str(options.get("wifi_schedule_on", DEFAULT_ON_TIME)),
            "days": list(options.get("wifi_schedule_days", DEFAULT_DAYS)),
            "resume_mode": str(options.get("wifi_schedule_resume_mode", "24")),
        }

    async def async_start(self) -> None:
        """Start the minute scheduler and immediately reconcile router state."""
        self._running = True
        await self.async_apply(force=True)
        self._cancel = async_track_time_change(self.hass, self._tick, second=0)

    async def async_stop(self) -> None:
        self._running = False
        if self._cancel:
            self._cancel()
            self._cancel = None

    @callback
    def _tick(self, now) -> None:
        if self._running and self.config["enabled"]:
            self.hass.async_create_task(self.async_apply())

    def _target(self) -> tuple[bool, bool]:
        """Return desired (2.4 GHz, 5 GHz) state at the current local time."""
        cfg = self.config
        from homeassistant.util import dt as dt_util

        current = dt_util.now()
        off = time.fromisoformat(cfg["off_time"])
        on = time.fromisoformat(cfg["on_time"])
        days = {DAY_INDEX[d] for d in cfg["days"] if d in DAY_INDEX}
        if not days:
            return {
                "all": (True, True),
                "24": (True, False),
                "5": (False, True),
            }.get(cfg.get("resume_mode", "24"), (True, False))

        minute = current.hour * 60 + current.minute
        off_minute = off.hour * 60 + off.minute
        on_minute = on.hour * 60 + on.minute
        if off_minute == on_minute:
            quiet = False
        elif off_minute > on_minute:
            quiet = (current.weekday() in days and minute >= off_minute) or (
                (current.weekday() - 1) % 7 in days and minute < on_minute
            )
        else:
            quiet = current.weekday() in days and on_minute <= minute < off_minute
        if quiet:
            return (False, False)
        mode = cfg.get("resume_mode", "24")
        return {
            "all": (True, True),
            "24": (True, False),
            "5": (False, True),
        }.get(mode, (True, False))

    async def async_apply(self, force: bool = False) -> None:
        """Reconcile radio states; failures are retried on the next minute tick."""
        # Time-change callbacks and startup reconciliation can overlap.
        # Serialize them to avoid duplicate commands reaching the router.
        if self._applying:
            return
        self._applying = True
        try:
            await self._async_apply(force=force)
        finally:
            self._applying = False

    async def _async_apply(self, force: bool = False) -> None:
        """Apply the current target while holding the reconciliation guard."""
        cfg = self.config
        if not cfg["enabled"]:
            self._last_target = None
            return
        target = self._target()
        if not force and target == self._last_target:
            return
        try:
            await self.hass.async_add_executor_job(
                self.coordinator.client.set_wifi, "24", target[0]
            )
            await self.hass.async_add_executor_job(
                self.coordinator.client.set_wifi, "5", target[1]
            )
        except BboxError as err:
            _LOGGER.warning("Wi-Fi schedule could not apply the requested state; retrying: %s", err)
            return
        self._last_target = target
        await self.coordinator.async_request_refresh()
        _LOGGER.info(
            "Wi-Fi schedule applied: 2.4 GHz %s, 5 GHz %s",
            "on" if target[0] else "off",
            "on" if target[1] else "off",
        )
