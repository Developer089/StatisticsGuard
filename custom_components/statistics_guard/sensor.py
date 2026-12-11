"""Sensors: number of glitches waiting for a fix and number of fixes made."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import GuardEntity
from .guard import StatisticsGuard

# The lists can be long; keep them out of the recorder (it rejects attributes over 16 kB).
_LISTS = frozenset(
    {"issues", "fixes", "report", "unresolved_operations", "series", "rebuild_preview", "rebuilds"}
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    guard: StatisticsGuard = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([PendingSensor(guard), FixedSensor(guard), DamagedSensor(guard)])


class PendingSensor(GuardEntity, SensorEntity):
    """Glitches found and not fixed yet."""

    _attr_icon = "mdi:chart-bell-curve-cumulative"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = _LISTS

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
            "issues": [self.guard.describe(p) for p in self.guard.pending[:50]],
            "report": self.guard.report(self.guard.pending[:50]),
        }


class FixedSensor(GuardEntity, SensorEntity):
    """Fixes made so far (each can be undone)."""

    _attr_icon = "mdi:wrench-check"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = _LISTS

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "fixed")

    @property
    def native_value(self) -> int:
        # The number of recorded fixes, for audit; whether they are verified
        # or the series still needs a rebuild is in the attributes.
        return len(self.guard.log)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        recent = self.guard.log[-50:]
        return {
            **self.guard.counts(),
            # Each fix keeps its original increase for audit next to the target
            # and the increase read back from the database after the fix.
            "fixes": [self.guard.describe_fix(e) for e in recent],
            "report": self.guard.report_fixes(recent),
            "unresolved_operations": [
                {
                    "issue_id": o["issue_id"],
                    "statistic_id": o["statistic_id"],
                    "kind": o["kind"],
                    "status": o["status"],
                    "reason": o.get("reason"),
                }
                for o in self.guard.operations
            ],
        }


class DamagedSensor(GuardEntity, SensorEntity):
    """Series whose sums no longer follow the meter (lost precision, drops, money)."""

    _attr_icon = "mdi:chart-line-variant"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = _LISTS

    def __init__(self, guard: StatisticsGuard) -> None:
        super().__init__(guard, "damaged")

    @property
    def native_value(self) -> int:
        return len(self.guard.damaged)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "series": self.guard.damaged_summary(),
            "rebuild_preview": self.guard.preview_summary(),
            "rebuilds": self.guard.rebuilds_summary(),
        }
