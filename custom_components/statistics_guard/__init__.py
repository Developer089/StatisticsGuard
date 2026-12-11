"""Statistics Guard: finds and corrects meter glitches in long-term energy statistics."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_ANCHOR,
    ATTR_FULL,
    ATTR_ISSUE_ID,
    ATTR_PREVIEW_ID,
    ATTR_STATISTIC_ID,
    DOMAIN,
    SERVICE_FIX,
    SERVICE_IGNORE,
    SERVICE_REBUILD,
    SERVICE_SCAN,
    SERVICE_UNDO,
)
from .guard import StatisticsGuard

PLATFORMS = [Platform.SENSOR, Platform.BUTTON]

ISSUE_SCHEMA = vol.Schema({vol.Optional(ATTR_ISSUE_ID): cv.string})
REBUILD_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_STATISTIC_ID): cv.string,
        vol.Optional(ATTR_ANCHOR): cv.datetime,
        vol.Optional(ATTR_PREVIEW_ID): cv.string,
    }
)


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

    async def _rebuild(call: ServiceCall) -> ServiceResponse:
        # Without a preview id this only plans and shows the rebuild; with
        # the id of the waiting preview it writes it.
        guard = _guard()
        if preview_id := call.data.get(ATTR_PREVIEW_ID):
            result = await guard.async_rebuild_confirm(preview_id)
        else:
            anchor = call.data.get(ATTR_ANCHOR)
            if anchor is not None and anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=dt_util.get_default_time_zone())
            result = await guard.async_rebuild_preview(call.data.get(ATTR_STATISTIC_ID), anchor)
        return {"result": result} if call.return_response else None

    if not hass.services.has_service(DOMAIN, SERVICE_SCAN):
        hass.services.async_register(
            DOMAIN, SERVICE_SCAN, _scan, vol.Schema({vol.Optional(ATTR_FULL, default=False): cv.boolean})
        )
        hass.services.async_register(DOMAIN, SERVICE_FIX, _fix, ISSUE_SCHEMA)
        hass.services.async_register(DOMAIN, SERVICE_UNDO, _undo, ISSUE_SCHEMA)
        hass.services.async_register(DOMAIN, SERVICE_IGNORE, _ignore, ISSUE_SCHEMA)
        hass.services.async_register(
            DOMAIN, SERVICE_REBUILD, _rebuild, REBUILD_SCHEMA, supports_response=SupportsResponse.OPTIONAL
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id).async_stop()
        if not hass.data[DOMAIN]:
            for service in (SERVICE_SCAN, SERVICE_FIX, SERVICE_UNDO, SERVICE_IGNORE, SERVICE_REBUILD):
                hass.services.async_remove(DOMAIN, service)
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
