"""Buttons: scan now, show what was found, fix it, undo the last fix."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import GuardEntity
from .guard import StatisticsGuard


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    guard: StatisticsGuard = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [ScanButton(guard), ShowButton(guard), FixButton(guard), UndoButton(guard), RebuildButton(guard)]
    )


class ShowButton(GuardEntity, ButtonEntity):
    """Lists the waiting glitches in a notification."""

    _attr_icon = "mdi:format-list-bulleted"

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "show")

    async def async_press(self) -> None:
        self.guard.async_show_pending()


class ScanButton(GuardEntity, ButtonEntity):
    _attr_icon = "mdi:magnify-scan"

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "scan")

    async def async_press(self) -> None:
        await self.guard.async_scan(full=True)


class FixButton(GuardEntity, ButtonEntity):
    """The manual confirmation: corrects every glitch that is waiting."""

    _attr_icon = "mdi:wrench"

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "fix")

    @property
    def available(self) -> bool:
        return bool(self.guard.pending)

    async def async_press(self) -> None:
        await self.guard.async_fix()


class UndoButton(GuardEntity, ButtonEntity):
    _attr_icon = "mdi:undo"

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "undo")

    @property
    def available(self) -> bool:
        return bool(self.guard.log)

    async def async_press(self) -> None:
        await self.guard.async_undo()


class RebuildButton(GuardEntity, ButtonEntity):
    """Plans the rebuild of the first damaged series and shows the preview.

    It never writes: the rebuild is written only by the `rebuild` service
    called with the id of this preview, after a person has read it.
    """

    _attr_icon = "mdi:chart-timeline-variant-shimmer"

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "rebuild")

    async def async_press(self) -> None:
        await self.guard.async_rebuild_preview()
