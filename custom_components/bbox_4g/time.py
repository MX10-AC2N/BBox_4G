"""Time entities: parental-control windows and Wi-Fi schedule."""
from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .parental_entities import build, manager_of
from .const import DOMAIN
from .devices import box_device_info
from .coordinator import BboxCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    manager = manager_of(hass, entry)
    entities = build("time", manager) if manager else []
    coordinator: BboxCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entities.extend([BboxWifiScheduleTime(entry, coordinator, "off"), BboxWifiScheduleTime(entry, coordinator, "on")])
    async_add_entities(entities)


class BboxWifiScheduleTime(TimeEntity):
    """Editable start/end times for the recurring Wi-Fi quiet period."""
    _attr_has_entity_name = True
    _attr_icon = "mdi:clock-outline"

    def __init__(self, entry: ConfigEntry, coordinator: BboxCoordinator, boundary: str) -> None:
        self._entry = entry
        self._boundary = boundary
        self._attr_unique_id = f"wifi_schedule_{boundary}"
        self._attr_translation_key = "wifi_schedule_off" if boundary == "off" else "wifi_schedule_on"
        self._attr_device_info = box_device_info(entry, coordinator.data)

    @property
    def native_value(self) -> time:
        options = self._entry.options or {}
        key = "wifi_schedule_off" if self._boundary == "off" else "wifi_schedule_on"
        return time.fromisoformat(str(options.get(key, "23:00" if self._boundary == "off" else "06:30")))

    async def async_set_value(self, value: time) -> None:
        options = dict(self._entry.options or {})
        key = "wifi_schedule_off" if self._boundary == "off" else "wifi_schedule_on"
        options[key] = value.strftime("%H:%M")
        off = time.fromisoformat(str(options.get("wifi_schedule_off", "23:00")))
        on = time.fromisoformat(str(options.get("wifi_schedule_on", "06:30")))
        if off <= on:
            raise HomeAssistantError("The Wi-Fi cut-off time must be later than the morning resume time.")
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()
