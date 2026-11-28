"""Shared entity base for Statistics Guard."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .guard import StatisticsGuard


class GuardEntity(Entity):
    """Entity that redraws whenever the guard's lists change."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, guard: StatisticsGuard, key: str) -> None:
        self.guard = guard
        self._attr_translation_key = key
        self._attr_unique_id = f"{guard.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, guard.entry.entry_id)},
            name="Statistics Guard",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.guard.async_add_listener(self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()
