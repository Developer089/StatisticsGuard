"""Statistics Guard: finds and corrects meter glitches in long-term energy statistics."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_FULL,
    ATTR_ISSUE_ID,
    DOMAIN,
    SERVICE_FIX,
    SERVICE_IGNORE,
    SERVICE_SCAN,
    SERVICE_UNDO,
)
from .guard import StatisticsGuard

PLATFORMS = [Platform.SENSOR, Platform.BUTTON]

ISSUE_SCHEMA = vol.Schema({vol.Optional(ATTR_ISSUE_ID): cv.string})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    guard = StatisticsGuard(hass, entry)
    await guard.async_load()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = guard
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    guard.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    def _guard() -> StatisticsGuard:
        return next(iter(hass.data[DOMAIN].values()))

    async def _scan(call: ServiceCall) -> None:
        await _guard().async_scan(full=call.data.get(ATTR_FULL, False))

    async def _fix(call: ServiceCall) -> None:
        await _guard().async_fix(call.data.get(ATTR_ISSUE_ID))

    async def _undo(call: ServiceCall) -> None:
        await _guard().async_undo(call.data.get(ATTR_ISSUE_ID))

    async def _ignore(call: ServiceCall) -> None:
        await _guard().async_ignore(call.data.get(ATTR_ISSUE_ID))

    if not hass.services.has_service(DOMAIN, SERVICE_SCAN):
        hass.services.async_register(
            DOMAIN, SERVICE_SCAN, _scan, vol.Schema({vol.Optional(ATTR_FULL, default=False): cv.boolean})
        )
        hass.services.async_register(DOMAIN, SERVICE_FIX, _fix, ISSUE_SCHEMA)
        hass.services.async_register(DOMAIN, SERVICE_UNDO, _undo, ISSUE_SCHEMA)
        hass.services.async_register(DOMAIN, SERVICE_IGNORE, _ignore, ISSUE_SCHEMA)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id).async_stop()
        if not hass.data[DOMAIN]:
            for service in (SERVICE_SCAN, SERVICE_FIX, SERVICE_UNDO, SERVICE_IGNORE):
                hass.services.async_remove(DOMAIN, service)
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
