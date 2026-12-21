"""Select entities for Bbox configuration."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BboxCoordinator
from .devices import box_device_info

OPTIONS = {
    "Wi-Fi complet (2,4 + 5 GHz)": "all",
    "2,4 GHz uniquement": "24",
    "5 GHz uniquement": "5",
}

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: BboxCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([BboxWifiResumeSelect(coordinator, entry)])

class BboxWifiResumeSelect(CoordinatorEntity, SelectEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "wifi_schedule_resume_mode"
    _attr_icon = "mdi:wifi-sync"
    _attr_options = list(OPTIONS)

    def __init__(self, coordinator: BboxCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = "wifi_schedule_resume_mode"
        self._attr_device_info = box_device_info(entry, coordinator.data)

    @property
    def current_option(self) -> str:
        value = (self._entry.options or {}).get("wifi_schedule_resume_mode", "24")
        return next((label for label, mode in OPTIONS.items() if mode == value), "2,4 GHz uniquement")

    async def async_select_option(self, option: str) -> None:
        options = dict(self._entry.options or {})
        options["wifi_schedule_resume_mode"] = OPTIONS[option]
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()
