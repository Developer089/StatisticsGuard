"""Sensors: number of glitches waiting for a fix and number of fixes made."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, ENERGY_UNIT
from .entity import GuardEntity
from .guard import StatisticsGuard


def _describe(issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "issue_id": issue["id"],
        "statistic_id": issue["statistic_id"],
        "hour": dt_util.as_local(dt_util.utc_from_timestamp(issue["start"])).isoformat(),
        "bogus_energy": issue["change"],
        "estimated_energy": issue.get("estimate", 0),
        "unit": ENERGY_UNIT,
    }


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    guard: StatisticsGuard = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([PendingSensor(guard), FixedSensor(guard)])


class PendingSensor(GuardEntity, SensorEntity):
    """Glitches found and not fixed yet."""

    _attr_icon = "mdi:chart-bell-curve-cumulative"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "pending")

    @property
    def native_value(self) -> int:
        return len(self.guard.pending)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "mode": self.guard.mode,
            "last_scan": self.guard.last_scan.isoformat() if self.guard.last_scan else None,
            "issues": [_describe(p) for p in self.guard.pending[:50]],
        }


class FixedSensor(GuardEntity, SensorEntity):
    """Fixes made so far (each can be undone)."""

    _attr_icon = "mdi:wrench-check"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "fixed")

    @property
    def native_value(self) -> int:
        return len(self.guard.log)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "fixes": [{**_describe(e), "fixed_at": e.get("fixed_at"), "mode": e.get("mode")} for e in self.guard.log[-50:]]
        }
