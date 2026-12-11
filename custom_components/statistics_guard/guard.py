"""Scans energy statistics for meter glitches and corrects them."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    async_list_statistic_ids,
    get_metadata,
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
    MAX_AUTO_FIXES,
    MODE_AUTO,
    NOTIFICATION_ID,
    REBUILD_NOTIFICATION_ID,
    REBUILD_VERIFY_TIMEOUT_S,
    VERIFY_TIMEOUT_S,
)
from .detect import HOUR, NEIGHBOUR_DAYS, find_glitches, hours_between
from .plan import (
    FIVE_MINUTES,
    STORAGE_VERSION,
    TABLE_5MIN,
    TABLE_HOUR,
    applied_steps,
    classify_fix,
    close,
    five_minute_clean,
    hour_of,
    log_counts,
    migrate_storage,
    needs_reconstruction,
    place_correction,
    probe_points,
    revalidate,
    reverse,
    target_change,
    undo_refusal,
)
from .rebuild import (
    MAX_MONEY_PER_HOUR,
    RebuildError,
    anchor_row,
    apply_steps,
    changes,
    diagnose_money,
    diagnose_series,
    find_anchor,
    month_table,
    monthly,
    rebuild_energy,
    rebuild_money,
    recent_price,
    rows_match,
    short_term_steps,
    stale_reason,
)

_LOGGER = logging.getLogger(__name__)

# Keep the history of fixes bounded; each entry is needed to undo that fix.
MAX_LOG = 500
# Windows (days) tried in turn to find the last hourly row before a time.
_PREDECESSOR_SEARCH_DAYS = (1, 7, 31, 366, None)
# An operation sent but not seen in the database this long is taken as not applied.
_UNVERIFIED_GIVE_UP = timedelta(hours=1)
# Rebuilds kept in the journal (their rows live in their own backup store).
MAX_REBUILDS = 20
# kWh per unit, to apply the power limit to energy read in its own unit.
_KWH_PER_UNIT = {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0, "GWh": 1e6}

# Operation states. Only "verified" counts as done.
OP_PREPARED = "prepared"
OP_SENT = "sent"
OP_UNVERIFIED = "unverified"
OP_CONFLICT = "conflict"
_OPEN_OPS = (OP_PREPARED, OP_SENT, OP_UNVERIFIED, OP_CONFLICT)


class _GuardStore(Store[dict[str, Any]]):
    """Storage that upgrades older formats by classifying, never by writing statistics."""

    async def _async_migrate_func(  # type: ignore[override]
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        return migrate_storage(old_major_version, old_data, ENERGY_UNIT)


class StatisticsGuard:
    """Holds the found glitches, the history of fixes and the scan schedule."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store = _GuardStore(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.pending: list[dict[str, Any]] = []
        self.log: list[dict[str, Any]] = []
        self.ignored: list[str] = []
        # Corrections in flight or needing a person: stored before anything is sent.
        self.operations: list[dict[str, Any]] = []
        # Series whose sums no longer follow the meter: statistic_id -> diagnosis.
        self.damaged: dict[str, dict[str, Any]] = {}
        # Journal of rebuilds; the original rows are in each one's backup store.
        self.rebuilds: list[dict[str, Any]] = []
        # The last rebuild preview, waiting for its confirmation (memory only).
        self.preview: dict[str, Any] | None = None
        self.full_scan_done = False
        self.last_scan: datetime | None = None
        self._listeners: set[Callable[[], None]] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        # Serialises scan, fix, undo and reconcile: none reads while another writes.
        self._lock = asyncio.Lock()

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
        self.operations = data.get("operations", [])
        self.damaged = data.get("damaged", {})
        self.rebuilds = data.get("rebuilds", [])
        self.full_scan_done = data.get("full_scan_done", False)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "pending": self.pending,
                "log": self.log[-MAX_LOG:],
                "ignored": self.ignored,
                "operations": self.operations,
                "damaged": self.damaged,
                "rebuilds": self.rebuilds[-MAX_REBUILDS:],
                "full_scan_done": self.full_scan_done,
            }
        )

    @callback
    def async_start(self) -> None:
        hours = max(1, int(self._settings.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS)))

        async def _tick(_now: datetime) -> None:
            await self.async_scan()

        async def _first(_now: datetime) -> None:
            # Read only: settle what an earlier run left in flight and check
            # fixes recorded by older versions, then the first scan.
            await self.async_reconcile()
            await self.async_scan()

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(hours=hours)))
        # First run shortly after start, once the recorder has settled.
        self._unsubs.append(async_call_later(self.hass, 120, _first))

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

    # ------------------------------------------------------------- reading

    async def _read(
        self,
        statistic_id: str,
        start: datetime,
        end: datetime | None,
        period: str,
        types: set[str],
        native: bool = False,
    ) -> list[dict[str, Any]]:
        """Rows of one statistic, `start` in epoch seconds.

        Sums and changes in kWh, or with `native` in the statistic's own unit
        (a rebuild writes them back in that unit, and money has no kWh).
        """
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start,
            end,
            {statistic_id},
            period,
            None if native else {"energy": ENERGY_UNIT},
            types,
        )
        return [dict(r) for r in rows.get(statistic_id, [])]

    async def _last_hour_before(self, statistic_id: str, before: float) -> float | None:
        """Start of the last hourly row before `before`, however far back; None if none.

        An outage can last days, so the search widens instead of assuming the
        row just before the scan window exists.
        """
        end = dt_util.utc_from_timestamp(before)
        for days in _PREDECESSOR_SEARCH_DAYS:
            start = dt_util.utc_from_timestamp(0) if days is None else end - timedelta(days=days)
            rows = await self._read(statistic_id, start, end, "hour", {"sum"})
            if rows:
                return float(rows[-1]["start"])
        return None

    async def _hour_row(self, statistic_id: str, hour_start: float) -> dict[str, Any] | None:
        start = dt_util.utc_from_timestamp(hour_start)
        rows = await self._read(statistic_id, start, start + timedelta(hours=1), "hour", {"sum", "change", "state"})
        return rows[0] if rows else None

    async def _five_minute_rows(self, statistic_id: str, hour_start: float) -> list[dict[str, Any]]:
        """The 5-minute rows of an hour together with the row just before it."""
        start = dt_util.utc_from_timestamp(hour_start - FIVE_MINUTES)
        return await self._read(statistic_id, start, start + timedelta(seconds=HOUR + FIVE_MINUTES), "5minute", {"sum"})

    async def _probe(self, statistic_id: str, table: str, start: float) -> float | None:
        begin = dt_util.utc_from_timestamp(start)
        length = timedelta(hours=1) if table == TABLE_HOUR else timedelta(seconds=FIVE_MINUTES)
        rows = await self._read(statistic_id, begin, begin + length, table, {"sum"})
        return rows[0].get("sum") if rows else None

    async def _probe_all(self, statistic_id: str, probes: list[dict[str, Any]]) -> list[float | None]:
        return [await self._probe(statistic_id, p["table"], float(p["start"])) for p in probes]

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
        if self._lock.locked() and not full:
            # A fix or another scan is running; the next tick catches up.
            return []
        async with self._lock:
            await self._reconcile_locked()
            full = full or not self.full_scan_done
            now = dt_util.utcnow()
            skip = (
                {e["id"] for e in self.log}
                | set(self.ignored)
                | {p["id"] for p in self.pending}
                | {o["issue_id"] for o in self.operations}
            )

            found: list[dict[str, Any]] = []
            for statistic_id in await self._statistic_ids():
                if full:
                    context_start = dt_util.utc_from_timestamp(0)
                    candidates_from = None
                    previous = None
                else:
                    window = now - timedelta(days=LOOKBACK_DAYS)
                    # Context for the gap and the estimate, kept apart from the candidates.
                    context_start = window - timedelta(days=NEIGHBOUR_DAYS + 1)
                    candidates_from = window.timestamp()
                    previous = await self._last_hour_before(statistic_id, context_start.timestamp())
                rows = await self._read(
                    statistic_id, context_start, None, "hour", {"change", "state", "sum", "last_reset"}
                )
                self._record_damage(
                    statistic_id,
                    diagnose_series(rows, skip_starts=self._fixed_starts(statistic_id)),
                    full,
                )
                found += find_glitches(
                    statistic_id,
                    rows,
                    self.max_kwh_per_hour,
                    skip,
                    previous_start=previous,
                    candidates_from=candidates_from,
                )

            await self._scan_money(full, now)
            self.full_scan_done = True
            self.last_scan = now
            if found:
                _LOGGER.warning("Found %d statistics glitch(es): %s", len(found), [f["id"] for f in found])
                self.pending += found
                # Automatic mode only corrects what a regular scan finds in the
                # last days, only clear cases, and only a few at a time: many
                # findings at once point to a sensor problem a person should see.
                auto = [f for f in found if not f.get("needs_review")]
                if self.mode == MODE_AUTO and not full and 0 < len(auto) <= MAX_AUTO_FIXES:
                    fixed = await self._fix_locked([f["id"] for f in auto], explicit=False)
                    self._notify(f"Fixed and verified {len(fixed)} meter glitch(es) automatically", fixed)
                else:
                    self._notify(
                        f"Found {len(found)} meter glitch(es). Press the **Fix found glitches** "
                        "button of Statistics Guard to correct them",
                        found,
                    )
            await self._async_save()
            self._notify_listeners()
            return found

    # ------------------------------------------------------------- display

    def _name(self, statistic_id: str) -> str:
        state = self.hass.states.get(statistic_id)
        return state.name if state else statistic_id

    @staticmethod
    def _local(ts: float | None) -> str | None:
        if ts is None:
            return None
        return f"{dt_util.as_local(dt_util.utc_from_timestamp(ts)):%Y-%m-%d %H:%M}"

    def describe(self, issue: dict[str, Any]) -> dict[str, Any]:
        """One waiting glitch in a form meant for people: which meter, which hour, how much."""
        hour = dt_util.as_local(dt_util.utc_from_timestamp(issue["start"]))
        return {
            "issue_id": issue["id"],
            "statistic_id": issue["statistic_id"],
            "name": self._name(issue["statistic_id"]),
            "hour": hour.isoformat(),
            "hour_text": f"{hour:%Y-%m-%d %H:%M}",
            "bogus_energy": issue["change"],
            "estimated_energy": target_change(issue),
            "hours_covered": issue.get("hours_covered"),
            "needs_review": bool(issue.get("needs_review")),
            "review_reasons": issue.get("review_reasons", []),
            "unit": ENERGY_UNIT,
        }

    def describe_fix(self, entry: dict[str, Any]) -> dict[str, Any]:
        """One recorded fix: the original glitch is kept for audit, not shown as current."""
        hour = dt_util.as_local(dt_util.utc_from_timestamp(entry["start"]))
        return {
            "issue_id": entry["id"],
            "statistic_id": entry["statistic_id"],
            "name": self._name(entry["statistic_id"]),
            "hour": hour.isoformat(),
            "hour_text": f"{hour:%Y-%m-%d %H:%M}",
            "original_change": entry.get("original_change", entry.get("change")),
            "target_change": target_change(entry),
            "verified_change": entry.get("verified_change"),
            "verified_at": entry.get("verified_at"),
            "status": entry.get("status"),
            "resolution": entry.get("resolution"),
            "five_minute": entry.get("five_minute"),
            "corrections": [
                {"start": self._local(a["start"]), "amount": a["amount"], "unit": a.get("unit", ENERGY_UNIT)}
                for a in entry.get("adjustments", [])
            ],
            "fixed_at": entry.get("fixed_at"),
            "mode": entry.get("mode"),
            "needs_reconstruction": needs_reconstruction(entry),
            "superseded_by": entry.get("superseded_by"),
            "unit": ENERGY_UNIT,
        }

    @property
    def _czech(self) -> bool:
        return self.hass.config.language == "cs"

    def report(self, issues: list[dict[str, Any]]) -> str:
        """Markdown table of waiting glitches, ready for a Markdown card."""
        czech = self._czech
        if not issues:
            return "Žádné chyby." if czech else "No glitches."
        head = (
            "| Měřič | Hodina | Chybný přírůstek | Cílový přírůstek | Poznámka |"
            if czech
            else "| Meter | Hour | Bogus increase | Target increase | Note |"
        )
        lines = [head, "|---|---|---:|---:|---|"]
        for d in map(self.describe, issues):
            name = str(d["name"]).replace("|", "/")
            note = ""
            if d["needs_review"]:
                note = "ke kontrole: " if czech else "review: "
                note += ", ".join(d["review_reasons"])
            lines.append(
                f"| {name}<br>`{d['statistic_id']}` | {d['hour_text']} "
                f"| {d['bogus_energy']:.3f} {ENERGY_UNIT} | {d['estimated_energy']:.3f} {ENERGY_UNIT} | {note} |"
            )
        return "\n".join(lines)

    def report_fixes(self, entries: list[dict[str, Any]]) -> str:
        """Markdown table of the history: original, target and verified increase."""
        czech = self._czech
        if not entries:
            return "Žádné opravy." if czech else "No fixes."
        head = (
            "| Měřič | Hodina | Původní přírůstek | Cílový přírůstek | Ověřený přírůstek | Ověřeno |"
            if czech
            else "| Meter | Hour | Original increase | Target increase | Verified increase | Verified |"
        )
        lines = [head, "|---|---|---:|---:|---:|---|"]
        for d in map(self.describe_fix, entries):
            name = str(d["name"]).replace("|", "/")
            verified = (
                f"{d['verified_change']:.3f} {ENERGY_UNIT}" if d["verified_change"] is not None else "–"
            )
            lines.append(
                f"| {name}<br>`{d['statistic_id']}` | {d['hour_text']} "
                f"| {d['original_change']:.3f} {ENERGY_UNIT} | {d['target_change']:.3f} {ENERGY_UNIT} "
                f"| {verified} | {self._verification_text(d)} |"
            )
        return "\n".join(lines)

    def _verification_text(self, d: dict[str, Any]) -> str:
        czech = self._czech
        status = d.get("status")
        if d.get("superseded_by"):
            return "nahrazeno přestavbou řady" if czech else "replaced by a series rebuild"
        if d.get("needs_reconstruction"):
            return (
                "hodina sedí, ale řada po ní ztratila přesnost: vyžaduje přestavbu"
                if czech
                else "the hour is right, but the series after it lost precision: needs a rebuild"
            )
        if status == "legacy":
            return "zatím neověřeno (starší verze)" if czech else "not checked yet (older version)"
        if status in ("not_applied", "unknown"):
            return (
                f"nesouhlasí s databází ({status}), zkontrolujte"
                if czech
                else f"does not match the database ({status}), please check"
            )
        when = d.get("verified_at") or ""
        when = when[:16].replace("T", " ")
        hourly = "hodinově" if czech else "hourly"
        five = {
            "clean": "5min v pořádku" if czech else "5-min clean",
            "spike": "5min vyžaduje kontrolu" if czech else "5-min needs a check",
        }.get(d.get("five_minute") or "", "5min nedostupné" if czech else "5-min unavailable")
        return f"{when} UTC, {hourly}; {five}"

    def _notify(self, headline: str, issues: list[dict[str, Any]]) -> None:
        lines = [
            f"- **{d['name']}** (`{d['statistic_id']}`) {d['hour_text']}: "
            f"{d['bogus_energy']:.3f} → {d['estimated_energy']:.3f} {ENERGY_UNIT}"
            + (" (review)" if d["needs_review"] else "")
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

    # ---------------------------------------------------------- operations

    def _open_operation(self, statistic_id: str) -> dict[str, Any] | None:
        return next(
            (o for o in self.operations if o["statistic_id"] == statistic_id and o["status"] in _OPEN_OPS),
            None,
        )

    async def _execute(self, op: dict[str, Any]) -> str:
        """Send the adjustments of an operation one by one and verify each.

        The operation is stored before each send, so a restart in between
        never sends it again: `async_reconcile` reads the probes instead and
        tells which adjustments the database holds. A timeout leaves the
        operation "unverified"; it is never resent automatically.
        """
        recorder = get_instance(self.hass)
        steps = op["adjustments"]
        for index in range(op.get("sent", 0), len(steps)):
            step = steps[index]
            op.update(status=OP_SENT, sent=index + 1, sent_at=dt_util.utcnow().isoformat())
            await self._async_save()
            recorder.async_adjust_statistics(
                op["statistic_id"],
                dt_util.utc_from_timestamp(step["start"]),
                float(step["amount"]),
                step.get("unit", ENERGY_UNIT),
            )
            state = await self._wait_applied(op, index + 1)
            if state != "ok":
                op["status"] = state
                await self._async_save()
                _LOGGER.error(
                    "Correction %s of %s step %d/%d is %s",
                    op["op_id"], op["statistic_id"], index + 1, len(steps), state,
                )
                return state
        return "ok"

    async def _wait_applied(self, op: dict[str, Any], count: int) -> str:
        """Wait until the probes show `count` adjustments: ok, unverified or conflict."""
        recorder = get_instance(self.hass)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + VERIFY_TIMEOUT_S
        try:
            async with asyncio.timeout(VERIFY_TIMEOUT_S):
                await recorder.async_block_till_done()
        except TimeoutError:
            pass
        while True:
            current = await self._probe_all(op["statistic_id"], op["probes"])
            applied = applied_steps(op["probes"], op["adjustments"], current)
            if applied == count:
                return "ok"
            if applied is None or applied > count:
                return OP_CONFLICT
            if loop.time() >= deadline:
                return OP_UNVERIFIED
            await asyncio.sleep(1)

    async def _prepare(
        self,
        kind: str,
        issue_id: str,
        statistic_id: str,
        hour_start: float,
        adjustments: list[dict[str, Any]],
        plan: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Store the operation with the probe sums it starts from, before sending anything.

        None when the hourly row to follow it by is missing: then nothing is
        stored and nothing may be sent.
        """
        rows_5 = await self._five_minute_rows(statistic_id, hour_start)
        probes = []
        for table, start in probe_points(adjustments, with_5min=bool(rows_5)):
            value = await self._probe(statistic_id, table, start)
            if value is None and table == TABLE_HOUR:
                _LOGGER.error("Hourly row %s of %s is missing; not correcting", start, statistic_id)
                return None
            if value is not None:
                probes.append({"table": table, "start": start, "sum": value})
        op = {
            "op_id": uuid.uuid4().hex,
            "kind": kind,
            "issue_id": issue_id,
            "statistic_id": statistic_id,
            "hour_start": hour_start,
            "unit": ENERGY_UNIT,
            "adjustments": adjustments,
            "probes": probes,
            "status": OP_PREPARED,
            "sent": 0,
            "created_at": dt_util.utcnow().isoformat(),
            "plan": plan,
        }
        self.operations.append(op)
        await self._async_save()
        return op

    # ----------------------------------------------------------------- fix

    async def async_fix(self, only_id: str | None = None) -> list[dict[str, Any]]:
        """Correct the pending glitches (or one of them) and verify each correction."""
        async with self._lock:
            ids = [p["id"] for p in self.pending if only_id is None or p["id"] == only_id]
            fixed = await self._fix_locked(ids, explicit=only_id is not None)
            await self._async_save()
            self._notify_listeners()
            return fixed

    async def _fix_locked(self, ids: list[str], explicit: bool) -> list[dict[str, Any]]:
        fixed: list[dict[str, Any]] = []
        for iid in ids:
            issue = next((p for p in self.pending if p["id"] == iid), None)
            if issue is None:
                continue
            try:
                entry = await self._fix_one(issue, explicit)
            except Exception:
                _LOGGER.exception("Correcting %s failed", iid)
                continue
            if entry is not None:
                fixed.append(entry)
        return fixed

    async def _fix_one(self, issue: dict[str, Any], explicit: bool) -> dict[str, Any] | None:
        """Revalidate one glitch against fresh data, plan, send, verify. Returns the log entry."""
        statistic_id = issue["statistic_id"]
        hour_start = float(issue["start"])
        if self._open_operation(statistic_id):
            _LOGGER.warning("%s has an unresolved correction; not touching it", statistic_id)
            return None
        row = await self._hour_row(statistic_id, hour_start)
        previous = await self._last_hour_before(statistic_id, hour_start)
        hours = hours_between(previous, hour_start)
        check = revalidate(
            issue,
            row.get("change") if row else None,
            hours,
            self.max_kwh_per_hour,
            row.get("sum") if row else None,
        )
        action = check["action"]
        if action == "review" and explicit and check["reason"] != "precision":
            action = "fix"
        if action in ("review", "conflict") or (issue.get("needs_review") and not explicit):
            issue["last_check"] = check["reason"]
            _LOGGER.warning("Not correcting %s: %s", issue["id"], check["reason"])
            return None
        if action in ("done", "not_a_glitch"):
            # Nothing to write: someone fixed it already, or it was not a glitch.
            self.pending.remove(issue)
            self.ignored.append(issue["id"])
            _LOGGER.warning("Dropped %s without writing: %s", issue["id"], check["reason"])
            return None

        assert row is not None
        current_change = float(row["change"])
        rows_5 = await self._five_minute_rows(statistic_id, hour_start)
        plan = place_correction(
            hour_start, current_change, target_change(issue), rows_5, self.max_kwh_per_hour, ENERGY_UNIT
        )
        if not plan["adjustments"]:
            # The 5-minute rows exist but do not explain the hour: a correction
            # at the hour start would only hide that. A rebuild has to decide.
            issue["last_check"] = plan["five_minute"]
            _LOGGER.warning("Not correcting %s: 5-minute rows are %s", issue["id"], plan["five_minute"])
            return None
        op = await self._prepare("fix", issue["id"], statistic_id, hour_start, plan["adjustments"], plan)
        if op is None:
            return None
        if await self._execute(op) != "ok":
            return None
        return await self._finish_fix(op, issue, plan, current_change)

    async def _finish_fix(
        self, op: dict[str, Any], issue: dict[str, Any], plan: dict[str, Any], current_change: float
    ) -> dict[str, Any]:
        statistic_id = issue["statistic_id"]
        hour_start = float(issue["start"])
        row = await self._hour_row(statistic_id, hour_start)
        verified_change = row.get("change") if row else None
        rows_5 = await self._five_minute_rows(statistic_id, hour_start)
        clean = five_minute_clean(rows_5, hour_start, self.max_kwh_per_hour)
        target = plan["target_change"]
        entry = {
            **issue,
            "original_change": issue.get("original_change", issue["change"]),
            "change_before_fix": current_change,
            "target_change": target,
            "adjustments": plan["adjustments"],
            "adjustment": sum(a["amount"] for a in plan["adjustments"]),
            "resolution": plan["resolution"],
            "five_minute": "unavailable" if clean is None else ("clean" if clean else "spike"),
            "verified_change": verified_change,
            "verified_at": dt_util.utcnow().isoformat(),
            "status": "verified" if close(verified_change, target) else "unknown",
            "fixed_at": dt_util.utcnow().isoformat(),
            "mode": self.mode,
            "op_id": op["op_id"],
        }
        self.log.append(entry)
        if issue in self.pending:
            self.pending.remove(issue)
        self.operations.remove(op)
        _LOGGER.warning(
            "Corrected %s at %s by %s; hourly change now %s (target %s)",
            statistic_id,
            dt_util.utc_from_timestamp(hour_start).isoformat(),
            [(a["start"], a["amount"]) for a in plan["adjustments"]],
            verified_change,
            target,
        )
        await self._async_save()
        return entry

    # ---------------------------------------------------------------- undo

    async def async_undo(self, only_id: str | None = None) -> dict[str, Any] | None:
        """Take back one fix (the last one by default), verify it, never touch that row again."""
        async with self._lock:
            entry = next(
                (
                    e
                    for e in reversed(self.log)
                    if (only_id is None or e["id"] == only_id) and e.get("adjustments")
                ),
                None,
            )
            if entry is None:
                return None
            statistic_id = entry["statistic_id"]
            hour_start = float(entry["start"])
            refusal = undo_refusal(entry)
            if refusal is not None:
                # Checked before reading or sending anything: putting back a
                # value of 1e20 kWh, or undoing against rebuilt sums, would
                # destroy the series again.
                _LOGGER.error("Not undoing %s: %s", entry["id"], refusal)
                entry["undo_refused"] = refusal
                await self._async_save()
                self._notify_listeners()
                return None
            if self._open_operation(statistic_id):
                _LOGGER.warning("%s has an unresolved correction; not undoing", statistic_id)
                return None
            row = await self._hour_row(statistic_id, hour_start)
            if not row or classify_fix(
                row.get("change"), float(entry.get("original_change", entry["change"])), target_change(entry)
            ) != "applied":
                # Only a fix the database still holds can be taken back exactly.
                _LOGGER.error("Not undoing %s: its hour no longer matches the recorded fix", entry["id"])
                entry["status"] = "unknown"
                await self._async_save()
                self._notify_listeners()
                return None
            op = await self._prepare("undo", entry["id"], statistic_id, hour_start, reverse(entry["adjustments"]))
            if op is None or await self._execute(op) != "ok":
                await self._async_save()
                self._notify_listeners()
                return None
            self._finish_undo(op, entry)
            await self._async_save()
            self._notify_listeners()
            return entry

    def _finish_undo(self, op: dict[str, Any], entry: dict[str, Any]) -> None:
        if entry in self.log:
            self.log.remove(entry)
        if entry["id"] not in self.ignored:
            self.ignored.append(entry["id"])
        if op in self.operations:
            self.operations.remove(op)
        _LOGGER.warning("Undid and verified the correction of %s", entry["id"])

    async def async_ignore(self, only_id: str | None = None) -> None:
        """Drop pending glitches without fixing them; they are not reported again.

        With an id it also dismisses an unresolved correction of that glitch
        once a person has checked the statistic.
        """
        async with self._lock:
            drop = [p for p in self.pending if only_id is None or p["id"] == only_id]
            self.ignored += [p["id"] for p in drop]
            self.pending = [p for p in self.pending if p not in drop]
            if only_id is not None:
                self.operations = [o for o in self.operations if o["issue_id"] != only_id]
            await self._async_save()
            self._notify_listeners()

    # ----------------------------------------------------------- reconcile

    async def async_reconcile(self) -> None:
        async with self._lock:
            await self._reconcile_locked()
            await self._async_save()
            self._notify_listeners()

    async def _reconcile_locked(self) -> None:
        """Read-only: settle operations left in flight and check fixes of older versions.

        Never sends an adjustment. An operation the database fully holds is
        finished; one it holds none of is dropped (the glitch stays pending
        and waits for a new decision); anything else waits for a person.
        """
        for op in list(self.operations):
            if op["status"] == OP_CONFLICT:
                continue
            current = await self._probe_all(op["statistic_id"], op["probes"])
            applied = applied_steps(op["probes"], op["adjustments"], current)
            total = len(op["adjustments"])
            if applied == total and op.get("sent", 0) >= total:
                await self._settle_complete(op)
            elif applied == 0:
                sent_at = op.get("sent_at")
                old = sent_at is None or dt_util.utcnow() - dt_util.parse_datetime(sent_at) > _UNVERIFIED_GIVE_UP  # type: ignore[operator]
                if op["status"] == OP_PREPARED or old:
                    _LOGGER.warning("Correction %s of %s was not applied; dropped", op["op_id"], op["statistic_id"])
                    self.operations.remove(op)
            else:
                op["status"] = OP_CONFLICT
                op["reason"] = "partially applied or changed by someone else"
                _LOGGER.error("Correction %s of %s needs a check: %s", op["op_id"], op["statistic_id"], op["reason"])

        for entry in self.log:
            if entry.get("status") != "legacy":
                continue
            row = await self._hour_row(entry["statistic_id"], float(entry["start"]))
            change = row.get("change") if row else None
            state = classify_fix(change, float(entry.get("original_change", entry["change"])), target_change(entry))
            entry["status"] = "verified" if state == "applied" else state
            entry["verified_change"] = change
            entry["verified_at"] = dt_util.utcnow().isoformat()
            entry["resolution"] = TABLE_HOUR
            rows_5 = await self._five_minute_rows(entry["statistic_id"], float(entry["start"]))
            clean = five_minute_clean(rows_5, float(entry["start"]), self.max_kwh_per_hour)
            entry["five_minute"] = "unavailable" if clean is None else ("clean" if clean else "spike")

    async def _settle_complete(self, op: dict[str, Any]) -> None:
        if op["kind"] == "fix":
            issue = next((p for p in self.pending if p["id"] == op["issue_id"]), None)
            if issue is None:
                self.operations.remove(op)
                return
            amount = sum(a["amount"] for a in op["adjustments"])
            plan = op.get("plan") or {
                "target_change": target_change(issue),
                "adjustments": op["adjustments"],
                "resolution": TABLE_5MIN
                if any(a["start"] != hour_of(a["start"]) for a in op["adjustments"])
                else TABLE_HOUR,
            }
            await self._finish_fix(op, issue, plan, plan["target_change"] - amount)
        else:
            entry = next((e for e in self.log if e["id"] == op["issue_id"]), None)
            if entry is not None:
                self._finish_undo(op, entry)
            elif op in self.operations:
                self.operations.remove(op)


    # ------------------------------------------------------------ diagnosis

    def _fixed_starts(self, statistic_id: str) -> set[float]:
        """Hours a fix set to an estimate on purpose; their sum does not follow the state."""
        return {float(e["start"]) for e in self.log if e["statistic_id"] == statistic_id}

    def _record_damage(self, statistic_id: str, diagnosis: dict[str, Any], full: bool, **extra: Any) -> None:
        """Keep what a scan found. Only a whole-history scan (or a rebuild) clears an entry."""
        if diagnosis["damaged"]:
            known = self.damaged.get(statistic_id)
            if full or known is None:
                self.damaged[statistic_id] = {**diagnosis, **extra, "seen_at": dt_util.utcnow().isoformat()}
            else:
                known["seen_at"] = dt_util.utcnow().isoformat()
        elif full:
            self.damaged.pop(statistic_id, None)

    async def _money_statistics(self) -> dict[str, str]:
        """Energy statistic -> money statistic that the Energy dashboard prices it with.

        An explicit cost/compensation statistic in the Energy settings wins;
        otherwise the cost sensor Home Assistant creates (`energy/info`
        returns the same mapping as `cost_sensors`).
        """
        mapping: dict[str, str] = dict(self.hass.data.get("energy", {}).get("cost_sensors", {}) or {})
        try:
            from homeassistant.components.energy.data import async_get_manager

            prefs = (await async_get_manager(self.hass)).data or {}
        except Exception:  # noqa: BLE001 - the energy integration is optional
            return mapping
        for source in prefs.get("energy_sources", []):
            pairs = [
                (source.get("stat_energy_from"), source.get("stat_cost")),
                (source.get("stat_energy_to"), source.get("stat_compensation")),
            ]
            pairs += [(f.get("stat_energy_from"), f.get("stat_cost")) for f in source.get("flow_from", [])]
            pairs += [(f.get("stat_energy_to"), f.get("stat_compensation")) for f in source.get("flow_to", [])]
            for energy_id, money_id in pairs:
                if energy_id and money_id:
                    mapping[energy_id] = money_id
        return mapping

    async def _scan_money(self, full: bool, now: datetime) -> None:
        """Money statistics of the watched energy: report hours no price explains.

        The energy power limit does not apply to money, and nothing is
        corrected here: money is only repaired by a rebuild of its energy.
        """
        watched = set(await self._statistic_ids())
        start = dt_util.utc_from_timestamp(0) if full else now - timedelta(days=LOOKBACK_DAYS)
        for energy_id, money_id in (await self._money_statistics()).items():
            if energy_id not in watched:
                continue
            rows = await self._read(money_id, start, None, "hour", {"change"}, native=True)
            self._record_damage(money_id, diagnose_money(rows), full, money_for=energy_id)

    def damaged_summary(self) -> list[dict[str, Any]]:
        """The damaged series in a form meant for people."""
        return [
            {
                "statistic_id": sid,
                "name": self._name(sid),
                "money_for": d.get("money_for"),
                "first_damage": self._local(d.get("first_damage")),
                "counts": d.get("counts", {}),
                "ranges": [
                    {"kind": r["kind"], "from": self._local(r["start"]), "to": self._local(r["end"]),
                     "hours": r["hours"]}
                    for r in d.get("ranges", [])[:10]
                ],
            }
            for sid, d in self.damaged.items()
        ]

    def counts(self) -> dict[str, int]:
        """Verified / unknown / 5-minute spikes / needs rebuild, next to the plain log length."""
        counts = log_counts(self.log)
        counts["damaged_series"] = len(self.damaged)
        return counts

    # -------------------------------------------------------------- rebuild

    def _t(self, czech: str, english: str) -> str:
        return czech if self._czech else english

    def _month_of(self, ts: float) -> str:
        return f"{dt_util.as_local(dt_util.utc_from_timestamp(ts)):%Y-%m}"

    async def _metadata(self, statistic_id: str) -> dict[str, Any] | None:
        found = await get_instance(self.hass).async_add_executor_job(
            partial(get_metadata, self.hass, statistic_ids={statistic_id})
        )
        return dict(found[statistic_id][1]) if statistic_id in found else None

    def _first_damaged_energy(self) -> str | None:
        for sid, diagnosis in self.damaged.items():
            return diagnosis.get("money_for") or sid
        return None

    async def async_rebuild_preview(
        self, statistic_id: str | None = None, anchor: datetime | None = None
    ) -> dict[str, Any] | None:
        """Plan the rebuild of one damaged series and show it. Writes nothing.

        The preview carries an id; only `async_rebuild_confirm` with that id
        writes, and only while the plan still matches the database.
        """
        async with self._lock:
            statistic_id = statistic_id or self._first_damaged_energy()
            if statistic_id is None:
                self.preview = None
                self._notify_rebuild(self._t("Žádná poškozená řada k přestavbě.", "No damaged series to rebuild."))
                self._notify_listeners()
                return None
            # A money series is rebuilt together with its energy.
            statistic_id = str(self.damaged.get(statistic_id, {}).get("money_for") or statistic_id)
            try:
                preview = await self._build_preview(statistic_id, anchor)
            except RebuildError as err:
                where = f" ({self._local(err.start)})" if err.start else ""
                self.preview = {"statistic_id": statistic_id, "error": err.reason, "error_at": self._local(err.start)}
                self._notify_rebuild(
                    self._t(
                        f"Řadu `{statistic_id}` nelze bezpečně přestavět: **{err.reason}**{where}. "
                        "Nic se nezapsalo; můžeš zadat jinou kotvu.",
                        f"`{statistic_id}` cannot be rebuilt safely: **{err.reason}**{where}. "
                        "Nothing was written; you can give another anchor.",
                    )
                )
                self._notify_listeners()
                return None
            self.preview = preview
            self._notify_rebuild(self._preview_text(preview))
            self._notify_listeners()
            return self.preview_summary()

    async def _build_preview(self, statistic_id: str, anchor: datetime | None) -> dict[str, Any]:
        meta = await self._metadata(statistic_id)
        if meta is None:
            raise RebuildError("unknown_statistic")
        if meta.get("source") != "recorder" or not meta.get("has_sum"):
            raise RebuildError("not_a_recorder_sum")
        unit = meta.get("unit_of_measurement")
        rows = await self._read(
            statistic_id, dt_util.utc_from_timestamp(0), None, "hour",
            {"state", "sum", "last_reset", "change"}, native=True,
        )
        diagnosis = diagnose_series(rows, skip_starts=self._fixed_starts(statistic_id))
        if anchor is not None:
            a_row = anchor_row(rows, hour_of(dt_util.as_utc(anchor).timestamp()))
        else:
            a_row = find_anchor(rows, diagnosis["first_damage"])
        a_start = float(a_row["start"])
        per_unit = _KWH_PER_UNIT.get(unit or "")
        max_per_hour = self.max_kwh_per_hour / per_unit if per_unit else None
        clean = rebuild_energy(rows, a_row, max_per_hour=max_per_hour)
        energy_change = changes(clean, float(a_row["sum"]))
        old = [r for r in rows if float(r["start"]) > a_start]

        money = None
        money_id = (await self._money_statistics()).get(statistic_id)
        if money_id:
            money = await self._build_money_preview(money_id, a_start, energy_change)

        return {
            "preview_id": uuid.uuid4().hex[:12],
            "statistic_id": statistic_id,
            "unit": unit,
            "metadata": meta,
            "anchor": a_start,
            "anchor_state": float(a_row["state"]),
            "anchor_sum": float(a_row["sum"]),
            "first_damage": diagnosis["first_damage"],
            "diagnosis": {"counts": diagnosis["counts"], "ranges": diagnosis["ranges"][:20]},
            "rows": clean,
            "last_sum_before": old[-1].get("sum") if old else None,
            "months": month_table(
                monthly(old, float(a_row["sum"]), self._month_of),
                monthly(clean, float(a_row["sum"]), self._month_of),
            ),
            "money": money,
            "created_at": dt_util.utcnow().isoformat(),
        }

    async def _build_money_preview(
        self, money_id: str, a_start: float, energy_change: dict[float, float]
    ) -> dict[str, Any]:
        meta = await self._metadata(money_id)
        result: dict[str, Any] = {
            "statistic_id": money_id,
            "unit": meta.get("unit_of_measurement") if meta else None,
        }
        try:
            if meta is None or meta.get("source") != "recorder" or not meta.get("has_sum"):
                raise RebuildError("not_a_recorder_sum")
            rows = await self._read(
                money_id, dt_util.utc_from_timestamp(a_start), None, "hour",
                {"state", "sum", "last_reset"}, native=True,
            )
            anchor = next((r for r in rows if float(r["start"]) == a_start), None)
            if anchor is None or anchor.get("sum") is None:
                raise RebuildError("anchor_missing", a_start)
            rebuilt = rebuild_money(rows, anchor, energy_change)
        except RebuildError as err:
            # Energy can still be rebuilt; the money series stays as it is.
            return {**result, "error": err.reason, "error_at": self._local(err.start)}
        old = [r for r in rows if float(r["start"]) > a_start]
        return {
            **result,
            "metadata": meta,
            "anchor_state": float(anchor["state"]),
            "anchor_sum": float(anchor["sum"]),
            "rows": rebuilt["rows"],
            "priced": rebuilt["priced"],
            "months": month_table(
                monthly(old, float(anchor["sum"]), self._month_of),
                monthly(rebuilt["rows"], float(anchor["sum"]), self._month_of),
            ),
        }

    def _money_summary(self, money: dict[str, Any] | None) -> dict[str, Any] | None:
        if money is None:
            return None
        if money.get("error"):
            return {"statistic_id": money["statistic_id"], "error": money["error"], "error_at": money.get("error_at")}
        return {
            "statistic_id": money["statistic_id"],
            "unit": money["unit"],
            "rows": len(money["rows"]),
            "last_sum_after": money["rows"][-1]["sum"],
            "priced_hours": [
                {"hour": self._local(q["start"]), "energy": round(q["energy"], 3), "price": q["price"],
                 "amount": q["amount"]}
                for q in money["priced"]
            ],
            "months": money["months"],
        }

    def preview_summary(self) -> dict[str, Any] | None:
        """The waiting preview without its rows, for the sensor and the service response."""
        p = self.preview
        if p is None:
            return None
        if p.get("error"):
            return {"statistic_id": p["statistic_id"], "error": p["error"], "error_at": p.get("error_at")}
        return {
            "preview_id": p["preview_id"],
            "statistic_id": p["statistic_id"],
            "unit": p["unit"],
            "anchor": self._local(p["anchor"]),
            "anchor_state": p["anchor_state"],
            "anchor_sum": p["anchor_sum"],
            "first_damage": self._local(p["first_damage"]),
            "damage": p["diagnosis"]["counts"],
            "rows": len(p["rows"]),
            "last_hour": self._local(p["rows"][-1]["start"]),
            "last_sum_before": p["last_sum_before"],
            "last_sum_after": p["rows"][-1]["sum"],
            "months": p["months"],
            "money": self._money_summary(p.get("money")),
            # The plan must end with the last complete hour: it is good until
            # the next hour is compiled.
            "valid_until": self._local(p["rows"][-1]["start"] + 2 * 3600 - 10 * 60),
        }

    def _preview_text(self, p: dict[str, Any]) -> str:
        s = self.preview_summary() or {}
        t = self._t
        lines = [
            t(f"**Náhled přestavby** `{p['statistic_id']}` (zatím se nic nezapsalo)",
              f"**Rebuild preview** `{p['statistic_id']}` (nothing written yet)"),
            "",
            t("Kotva", "Anchor") + f": {s['anchor']}, state {s['anchor_state']}, sum {s['anchor_sum']} {s['unit']}",
            t("První poškození", "First damage") + f": {s['first_damage']} {s['damage']}",
            t("Řádků k přepsání", "Rows to rewrite") + f": {s['rows']} (→ {s['last_hour']})",
            t("Poslední součet", "Last sum") + f": {s['last_sum_before']} → {s['last_sum_after']} {s['unit']}",
            "",
            f"| {t('Měsíc', 'Month')} | {t('Před', 'Before')} | {t('Po', 'After')} |",
            "|---|---:|---:|",
        ]
        lines += [f"| {m['month']} | {m['before']} | {m['after']} |" for m in s["months"]]
        money = s.get("money")
        if money and money.get("error"):
            lines += ["", t("Peněžní řada", "Money series") + f" `{money['statistic_id']}`: "
                      + t("nepřestaví se", "not rebuilt") + f" ({money['error']} {money.get('error_at') or ''})"]
        elif money:
            lines += ["", t("Peněžní řada", "Money series") + f" `{money['statistic_id']}`: {money['rows']} "
                      + t("řádků", "rows") + f", sum → {money['last_sum_after']} {money['unit']}"]
            lines += [f"- {q['hour']}: {q['energy']} × {q['price']} = {q['amount']} {money['unit']}"
                      for q in money["priced_hours"][:20]]
            lines += ["", f"| {t('Měsíc', 'Month')} | {t('Před', 'Before')} | {t('Po', 'After')} |", "|---|---:|---:|"]
            lines += [f"| {m['month']} | {m['before']} | {m['after']} |" for m in money["months"]]
        lines += [
            "",
            t(f"Zapsat: služba `statistics_guard.rebuild` s `preview_id: {p['preview_id']}`, "
              f"mezi 8. a 50. minutou hodiny, nejpozději {s['valid_until']}.",
              f"To write it: service `statistics_guard.rebuild` with `preview_id: {p['preview_id']}`, "
              f"between minute 8 and 50 of the hour, at the latest {s['valid_until']}."),
        ]
        return "\n".join(lines)

    def _notify_rebuild(self, message: str) -> None:
        persistent_notification.async_create(
            self.hass, message, self._t("Statistics Guard: přestavba řady", "Statistics Guard: series rebuild"),
            REBUILD_NOTIFICATION_ID,
        )

    async def async_rebuild_confirm(self, preview_id: str) -> dict[str, Any] | None:
        """Write the rebuild of the waiting preview with this id, then read it back.

        Order: short-term rows of the running hour first (the next hourly
        compile continues from the last 5-minute sum), then the hourly rows
        as absolute values. The original rows are saved in their own store
        before anything is sent, and the operation is in the journal.
        """
        async with self._lock:
            p = self.preview
            if p is None or p.get("error") or p.get("preview_id") != preview_id:
                self._notify_rebuild(self._t(
                    "Náhled s tímto id neexistuje (nebo už vypršel). Vytvoř nový.",
                    "No preview with this id (or it expired). Make a new one.",
                ))
                return None
            try:
                op = await self._rebuild_locked(p)
            except RebuildError as err:
                self._notify_rebuild(self._t(
                    f"Přestavba `{p['statistic_id']}` se nezapsala celá: **{err.reason}**. "
                    "Podrobnosti jsou v deníku přestaveb; vytvoř nový náhled.",
                    f"Rebuild of `{p['statistic_id']}` not fully written: **{err.reason}**. "
                    "See the rebuild journal; make a new preview.",
                ))
                self._notify_listeners()
                return None
            self.preview = None
            await self._async_save()
            self._notify_listeners()
            self._notify_rebuild(self._t(
                f"Přestavba `{op['statistic_id']}`: **{op['status']}**. Hodinových řádků {op['rows']}, "
                f"poslední součet {op['last_sum']}, pětiminutový součet {op.get('short_term_sum')}. "
                f"Záloha původních řádků: `.storage/{op['backup_key']}`.",
                f"Rebuild of `{op['statistic_id']}`: **{op['status']}**. Hourly rows {op['rows']}, "
                f"last sum {op['last_sum']}, 5-minute sum {op.get('short_term_sum')}. "
                f"Backup of the original rows: `.storage/{op['backup_key']}`.",
            ))
            return op

    async def _current_rows(self, statistic_id: str, since: float) -> list[dict[str, Any]]:
        return await self._read(
            statistic_id, dt_util.utc_from_timestamp(since), None, "hour",
            {"state", "sum", "last_reset"}, native=True,
        )

    async def _short_term_row(self, statistic_id: str, start: float) -> float | None:
        begin = dt_util.utc_from_timestamp(start)
        rows = await self._read(statistic_id, begin, begin + timedelta(seconds=FIVE_MINUTES), "5minute", {"sum"},
                                native=True)
        return rows[0].get("sum") if rows else None

    @staticmethod
    def _check_unchanged(planned: dict[str, Any], current: list[dict[str, Any]], anchor: float) -> None:
        """The database still holds what the plan was made from: same anchor, same states, no new hour."""
        a_now = next((r for r in current if float(r["start"]) == anchor), None)
        if (
            a_now is None
            or not close(a_now.get("sum"), planned["anchor_sum"], 1e-6)
            or not close(a_now.get("state"), planned["anchor_state"], 1e-6)
        ):
            raise RebuildError("anchor_changed")
        if not rows_match(planned["rows"], current, "state", 1e-6):
            raise RebuildError("states_changed")
        if max(float(r["start"]) for r in current) != float(planned["rows"][-1]["start"]):
            raise RebuildError("stale")

    async def _rebuild_locked(self, p: dict[str, Any]) -> dict[str, Any]:
        statistic_id, anchor = p["statistic_id"], float(p["anchor"])
        money = p["money"] if p.get("money") and not p["money"].get("error") else None
        now = dt_util.utcnow().timestamp()
        reason = stale_reason(p["rows"][-1]["start"], now)
        if reason is None and money is not None:
            reason = stale_reason(money["rows"][-1]["start"], now)
        if reason is not None:
            raise RebuildError(reason)
        for sid in (statistic_id, money["statistic_id"] if money else None):
            if sid and self._open_operation(sid):
                raise RebuildError("open_correction")

        e_now = await self._current_rows(statistic_id, anchor)
        self._check_unchanged(p, e_now, anchor)
        m_now: list[dict[str, Any]] = []
        if money is not None:
            m_now = await self._current_rows(money["statistic_id"], anchor)
            self._check_unchanged(money, m_now, anchor)

        # The running hour: its short-term rows must end where the clean series is.
        hour_start = float(int(now) - int(now) % HOUR)
        e5 = await self._read(statistic_id, dt_util.utc_from_timestamp(hour_start), None, "5minute",
                              {"state", "sum", "last_reset"}, native=True)
        if not e5:
            raise RebuildError("no_short_term_rows")
        last_state = float(e5[-1]["state"])
        if last_state < p["rows"][-1]["state"] - 1e-9:
            raise RebuildError("short_term_state_falls")
        e_target = round(p["anchor_sum"] + round(last_state - p["anchor_state"], 3), 3)
        e_steps = short_term_steps(float(e5[-1]["sum"]), e_target)
        m5: list[dict[str, Any]] = []
        m_target: float | None = None
        m_steps: list[float] = []
        target: float
        if money is not None:
            m5 = await self._read(money["statistic_id"], dt_util.utc_from_timestamp(hour_start), None, "5minute",
                                  {"state", "sum", "last_reset"}, native=True)
            if not m5:
                raise RebuildError("no_short_term_rows")
            last = money["rows"][-1]
            if m5[-1].get("last_reset") == last.get("last_reset"):
                target = last["sum"] + (float(m5[-1]["state"]) - last["state"])
            else:
                # The money cycle restarted in this hour: price its clean energy.
                price = recent_price(money["rows"], changes(p["rows"], p["anchor_sum"]))
                if price is None:
                    raise RebuildError("no_price")
                target = last["sum"] + (e_target - p["rows"][-1]["sum"]) * price
            m_target = round(target, 4)
            if abs(m_target - last["sum"]) > MAX_MONEY_PER_HOUR:
                raise RebuildError("money_implausible")
            m_steps = short_term_steps(float(m5[-1]["sum"]), m_target)

        # Backup first, then the journal entry, then the writes.
        op_id = uuid.uuid4().hex
        backup_key = f"{DOMAIN}.{self.entry.entry_id}.rebuild_{op_id[:12]}"
        await Store[dict[str, Any]](self.hass, 1, backup_key).async_save(
            {
                "statistic_id": statistic_id,
                "anchor": anchor,
                "hour": e_now,
                "five_minute": e5,
                "money": {"statistic_id": money["statistic_id"], "hour": m_now, "five_minute": m5}
                if money is not None
                else None,
                "created_at": dt_util.utcnow().isoformat(),
            }
        )
        op: dict[str, Any] = {
            "op_id": op_id,
            "kind": "rebuild",
            "preview_id": p["preview_id"],
            "statistic_id": statistic_id,
            "money_statistic_id": money["statistic_id"] if money else None,
            "anchor": anchor,
            "anchor_sum": p["anchor_sum"],
            "rows": len(p["rows"]),
            "last_sum": p["rows"][-1]["sum"],
            "short_term_start": float(e5[0]["start"]),
            "short_term_target": e_target,
            "short_term_steps": e_steps,
            "money_short_term_target": m_target,
            "money_short_term_steps": m_steps,
            "backup_key": backup_key,
            "status": OP_PREPARED,
            "created_at": dt_util.utcnow().isoformat(),
        }
        self.rebuilds.append(op)
        await self._async_save()

        op["status"] = OP_SENT
        await self._async_save()
        try:
            await self._adjust_short_term(statistic_id, e5, e_steps, p["unit"])
            if money is not None:
                await self._adjust_short_term(money["statistic_id"], m5, m_steps, money["unit"])
            self._import_hourly(p["metadata"], p["rows"])
            if money is not None:
                self._import_hourly(money["metadata"], money["rows"])
            op.update(await self._verify_rebuild(p, money, e5, e_target, m5, m_target))
        except Exception as err:
            op.update(status=OP_UNVERIFIED, error=str(err))
            await self._async_save()
            _LOGGER.exception("Rebuild %s of %s did not complete", op_id, statistic_id)
            raise RebuildError("write_failed") from err

        # The fixes made inside the rebuilt range belong to sums that no longer exist.
        for entry in self.log:
            if entry["statistic_id"] in (statistic_id, op["money_statistic_id"]) and float(entry["start"]) > anchor:
                entry["superseded_by"] = op_id
        if op["status"] == "verified":
            self.damaged.pop(statistic_id, None)
            if money is not None:
                self.damaged.pop(money["statistic_id"], None)
        await self._async_save()
        _LOGGER.warning("Rebuilt %s from %s: %s", statistic_id, self._local(anchor), op["status"])
        return op

    async def _adjust_short_term(
        self, statistic_id: str, rows_5: list[dict[str, Any]], steps: list[float], unit: str | None
    ) -> None:
        """Send the steps from the first 5-minute row of the hour; wait for each on the last row."""
        recorder = get_instance(self.hass)
        first, last = float(rows_5[0]["start"]), float(rows_5[-1]["start"])
        expected = apply_steps(float(rows_5[-1]["sum"]), steps)
        for step, value in zip(steps, expected, strict=True):
            recorder.async_adjust_statistics(statistic_id, dt_util.utc_from_timestamp(first), step, unit or "")
            if not await self._wait_until(partial(self._short_term_matches, statistic_id, last, value)):
                raise RebuildError("short_term_unverified")

    async def _short_term_matches(self, statistic_id: str, start: float, value: float) -> bool:
        return close(await self._short_term_row(statistic_id, start), value)

    async def _wait_until(self, check: Callable[[], Any]) -> bool:
        """Let the recorder finish its queue, then read until `check` holds or time is up."""
        recorder = get_instance(self.hass)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + REBUILD_VERIFY_TIMEOUT_S
        while True:
            try:
                async with asyncio.timeout(REBUILD_VERIFY_TIMEOUT_S):
                    await recorder.async_block_till_done()
            except TimeoutError:
                pass
            if await check():
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(1)

    def _import_hourly(self, meta: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        """Hourly rows as absolute values; the recorder updates hours that exist."""
        metadata: Any = {
            "has_sum": True,
            "mean_type": meta.get("mean_type", StatisticMeanType.NONE),
            "name": meta.get("name"),
            "source": "recorder",
            "statistic_id": meta["statistic_id"],
            "unit_class": meta.get("unit_class"),
            "unit_of_measurement": meta.get("unit_of_measurement"),
        }
        stats: Any = [
            {
                "start": dt_util.utc_from_timestamp(r["start"]),
                "state": r["state"],
                "sum": r["sum"],
                # Sent explicitly: an import sets every column it is not given to null.
                "last_reset": dt_util.utc_from_timestamp(r["last_reset"]) if r.get("last_reset") else None,
            }
            for r in rows
        ]
        async_import_statistics(self.hass, metadata, stats)

    async def _verify_rebuild(
        self,
        p: dict[str, Any],
        money: dict[str, Any] | None,
        e5: list[dict[str, Any]],
        e_target: float,
        m5: list[dict[str, Any]],
        m_target: float | None,
    ) -> dict[str, Any]:
        """Read the rebuilt rows back: every hourly sum and the last 5-minute sum."""
        anchor = float(p["anchor"])

        async def hourly() -> bool:
            ok = rows_match(p["rows"], await self._current_rows(p["statistic_id"], anchor), "sum", 1e-3)
            if ok and money is not None:
                ok = rows_match(money["rows"], await self._current_rows(money["statistic_id"], anchor), "sum", 1e-3)
            return ok

        hourly_ok = await self._wait_until(hourly)
        short_sum = await self._short_term_row(p["statistic_id"], float(e5[-1]["start"]))
        short_ok = close(short_sum, e_target)
        if money is not None and m_target is not None:
            short_ok = short_ok and close(
                await self._short_term_row(money["statistic_id"], float(m5[-1]["start"])), m_target
            )
        return {
            "status": "verified" if hourly_ok and short_ok else OP_UNVERIFIED,
            "hourly_verified": hourly_ok,
            "short_term_verified": short_ok,
            "short_term_sum": short_sum,
            "verified_at": dt_util.utcnow().isoformat(),
        }

    def rebuilds_summary(self) -> list[dict[str, Any]]:
        return [
            {
                "statistic_id": o["statistic_id"],
                "money_statistic_id": o.get("money_statistic_id"),
                "anchor": self._local(o["anchor"]),
                "rows": o["rows"],
                "last_sum": o["last_sum"],
                "status": o["status"],
                "backup_key": o["backup_key"],
                "created_at": o["created_at"],
                "error": o.get("error"),
            }
            for o in self.rebuilds[-5:]
        ]
