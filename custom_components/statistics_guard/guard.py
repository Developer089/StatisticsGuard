"""Scans energy statistics for meter glitches and corrects them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    async_list_statistic_ids,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ENTITIES,
    CONF_MAX_POWER_KW,
    CONF_MODE,
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_MAX_POWER_KW,
    DEFAULT_MODE,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    ENERGY_UNIT,
    LOOKBACK_DAYS,
    MODE_AUTO,
    NOTIFICATION_ID,
)
from .detect import find_glitches

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# Keep the history of fixes bounded; each entry is needed to undo that fix.
MAX_LOG = 500


class StatisticsGuard:
    """Holds the found glitches, the history of fixes and the scan schedule."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.pending: list[dict[str, Any]] = []
        self.log: list[dict[str, Any]] = []
        self.ignored: list[str] = []
        self.full_scan_done = False
        self.last_scan: datetime | None = None
        self._listeners: set[Callable[[], None]] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._scanning = False

    # ------------------------------------------------------------ settings

    @property
    def _settings(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    @property
    def mode(self) -> str:
        return self._settings.get(CONF_MODE, DEFAULT_MODE)

    @property
    def max_kwh_per_hour(self) -> float:
        return float(self._settings.get(CONF_MAX_POWER_KW, DEFAULT_MAX_POWER_KW))

    # ----------------------------------------------------------- lifecycle

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.pending = data.get("pending", [])
        self.log = data.get("log", [])
        self.ignored = data.get("ignored", [])
        self.full_scan_done = data.get("full_scan_done", False)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "pending": self.pending,
                "log": self.log[-MAX_LOG:],
                "ignored": self.ignored,
                "full_scan_done": self.full_scan_done,
            }
        )

    @callback
    def async_start(self) -> None:
        hours = max(1, int(self._settings.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS)))

        async def _tick(_now: datetime) -> None:
            await self.async_scan()

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(hours=hours)))
        # First scan shortly after start, once the recorder has settled.
        self._unsubs.append(async_call_later(self.hass, 120, _tick))

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            listener()

    # ---------------------------------------------------------------- scan

    async def _energy_dashboard_ids(self) -> set[str]:
        """Statistics used by the Energy dashboard: sources and individual devices."""
        try:
            from homeassistant.components.energy.data import async_get_manager

            prefs = (await async_get_manager(self.hass)).data or {}
        except Exception:  # noqa: BLE001 - the energy integration is optional
            _LOGGER.warning("Energy dashboard is not available; choose the sensors to watch in the options")
            return set()
        ids: set[str | None] = set()
        for source in prefs.get("energy_sources", []):
            ids.update((source.get("stat_energy_from"), source.get("stat_energy_to")))
            # Older Home Assistant nests the grid sensors in flow lists.
            ids.update(f.get("stat_energy_from") for f in source.get("flow_from", []))
            ids.update(f.get("stat_energy_to") for f in source.get("flow_to", []))
        ids.update(d.get("stat_consumption") for d in prefs.get("device_consumption", []))
        return {i for i in ids if i}

    async def _statistic_ids(self) -> list[str]:
        """Energy statistics to watch: the configured sensors, else the Energy dashboard ones.

        Deliberately not "every energy statistic": an installation holds many
        helper and legacy sensors whose large values are not glitches.
        """
        wanted = set(self._settings.get(CONF_ENTITIES) or []) or await self._energy_dashboard_ids()
        meta = await async_list_statistic_ids(self.hass, statistic_type="sum")
        return [
            m["statistic_id"]
            for m in meta
            if m.get("unit_class") == "energy" and m["statistic_id"] in wanted
        ]

    async def async_scan(self, full: bool = False) -> list[dict[str, Any]]:
        """Look for glitches. Returns the ones found by this scan."""
        if self._scanning:
            return []
        self._scanning = True
        try:
            full = full or not self.full_scan_done
            now = dt_util.utcnow()
            start = dt_util.utc_from_timestamp(0) if full else now - timedelta(days=LOOKBACK_DAYS)
            skip = {e["id"] for e in self.log} | set(self.ignored) | {p["id"] for p in self.pending}
            recorder = get_instance(self.hass)

            found: list[dict[str, Any]] = []
            for statistic_id in await self._statistic_ids():
                rows = await recorder.async_add_executor_job(
                    statistics_during_period,
                    self.hass,
                    start,
                    None,
                    {statistic_id},
                    "hour",
                    {"energy": ENERGY_UNIT},
                    {"change", "state"},
                )
                found += find_glitches(
                    statistic_id, rows.get(statistic_id, []), self.max_kwh_per_hour, skip
                )

            self.full_scan_done = True
            self.last_scan = now
            if found:
                _LOGGER.warning("Found %d statistics glitch(es): %s", len(found), [f["id"] for f in found])
                self.pending += found
                # Automatic mode only corrects what a regular scan finds in the
                # last days. Findings from a whole-history scan always wait for
                # the Fix button: there may be many and some may be intended.
                if self.mode == MODE_AUTO and not full:
                    fixed = await self.async_fix()
                    self._notify(f"Fixed {len(fixed)} meter glitch(es) automatically", fixed)
                else:
                    self._notify(
                        f"Found {len(found)} meter glitch(es). Press the **Fix found glitches** "
                        "button of Statistics Guard to correct them",
                        found,
                    )
            await self._async_save()
            self._notify_listeners()
            return found
        finally:
            self._scanning = False

    # ------------------------------------------------------------- display

    def describe(self, issue: dict[str, Any]) -> dict[str, Any]:
        """One glitch in a form meant for people: which meter, which hour, how much."""
        state = self.hass.states.get(issue["statistic_id"])
        hour = dt_util.as_local(dt_util.utc_from_timestamp(issue["start"]))
        return {
            "issue_id": issue["id"],
            "statistic_id": issue["statistic_id"],
            "name": state.name if state else issue["statistic_id"],
            "hour": hour.isoformat(),
            "hour_text": f"{hour:%Y-%m-%d %H:%M}",
            "bogus_energy": issue["change"],
            "estimated_energy": issue.get("estimate", 0),
            "unit": ENERGY_UNIT,
        }

    def report(self, issues: list[dict[str, Any]]) -> str:
        """Markdown table of glitches, ready for a Markdown card."""
        czech = self.hass.config.language == "cs"
        if not issues:
            return "Žádné chyby." if czech else "No glitches."
        head = (
            "| Měřič | Hodina | Chybná energie | Odhad |"
            if czech
            else "| Meter | Hour | Bogus energy | Estimate |"
        )
        lines = [head, "|---|---|---:|---:|"]
        for d in map(self.describe, issues):
            name = str(d["name"]).replace("|", "/")
            lines.append(
                f"| {name}<br>`{d['statistic_id']}` | {d['hour_text']} "
                f"| {d['bogus_energy']:.1f} {ENERGY_UNIT} | {d['estimated_energy']:.2f} {ENERGY_UNIT} |"
            )
        return "\n".join(lines)

    def _notify(self, headline: str, issues: list[dict[str, Any]]) -> None:
        lines = [
            f"- **{d['name']}** (`{d['statistic_id']}`) {d['hour_text']}: "
            f"{d['bogus_energy']:.1f} → {d['estimated_energy']:.2f} {ENERGY_UNIT}"
            for d in map(self.describe, issues[:20])
        ]
        if len(issues) > 20:
            lines.append(f"- … +{len(issues) - 20}")
        persistent_notification.async_create(
            self.hass, headline + ":\n\n" + "\n".join(lines), "Statistics Guard", NOTIFICATION_ID
        )

    @callback
    def async_show_pending(self) -> None:
        """Show the glitches that wait for a fix in a notification."""
        if self.pending:
            self._notify(f"{len(self.pending)} meter glitch(es) waiting for a fix", self.pending)
        else:
            persistent_notification.async_create(
                self.hass, "No meter glitches are waiting for a fix.", "Statistics Guard", NOTIFICATION_ID
            )

    # ----------------------------------------------------------------- fix

    async def async_fix(self, only_id: str | None = None) -> list[dict[str, Any]]:
        """Replace the bogus energy of the pending glitches (or of one of them) by its estimate."""
        todo = [p for p in self.pending if only_id is None or p["id"] == only_id]
        recorder = get_instance(self.hass)
        for issue in todo:
            # Lowers the sum of this hour and of every later row, so that the
            # hour ends up with its estimated energy instead of the bogus one.
            adjustment = issue.get("adjustment", -issue["change"])
            recorder.async_adjust_statistics(
                issue["statistic_id"],
                dt_util.utc_from_timestamp(issue["start"]),
                adjustment,
                ENERGY_UNIT,
            )
            self.log.append(
                {**issue, "adjustment": adjustment, "fixed_at": dt_util.utcnow().isoformat(), "mode": self.mode}
            )
            _LOGGER.warning(
                "Corrected %s at %s by %.3f %s",
                issue["statistic_id"],
                dt_util.utc_from_timestamp(issue["start"]).isoformat(),
                adjustment,
                ENERGY_UNIT,
            )
        done = {i["id"] for i in todo}
        self.pending = [p for p in self.pending if p["id"] not in done]
        await self._async_save()
        self._notify_listeners()
        return todo

    async def async_undo(self, only_id: str | None = None) -> dict[str, Any] | None:
        """Take back one fix (the last one by default) and never touch that row again."""
        entry = next((e for e in reversed(self.log) if only_id is None or e["id"] == only_id), None)
        if entry is None:
            return None
        get_instance(self.hass).async_adjust_statistics(
            entry["statistic_id"],
            dt_util.utc_from_timestamp(entry["start"]),
            -entry["adjustment"],
            ENERGY_UNIT,
        )
        self.log.remove(entry)
        self.ignored.append(entry["id"])
        _LOGGER.warning("Undid the correction of %s", entry["id"])
        await self._async_save()
        self._notify_listeners()
        return entry

    async def async_ignore(self, only_id: str | None = None) -> None:
        """Drop pending glitches without fixing them; they are not reported again."""
        drop = [p for p in self.pending if only_id is None or p["id"] == only_id]
        self.ignored += [p["id"] for p in drop]
        self.pending = [p for p in self.pending if p not in drop]
        await self._async_save()
        self._notify_listeners()
