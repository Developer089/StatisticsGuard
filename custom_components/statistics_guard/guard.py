"""Scans energy statistics for meter glitches and corrects them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any
import uuid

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
    MAX_AUTO_FIXES,
    MODE_AUTO,
    NOTIFICATION_ID,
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
    migrate_storage,
    place_correction,
    probe_points,
    reverse,
    revalidate,
    target_change,
)

_LOGGER = logging.getLogger(__name__)

# Keep the history of fixes bounded; each entry is needed to undo that fix.
MAX_LOG = 500
# Windows (days) tried in turn to find the last hourly row before a time.
_PREDECESSOR_SEARCH_DAYS = (1, 7, 31, 366, None)
# An operation sent but not seen in the database this long is taken as not applied.
_UNVERIFIED_GIVE_UP = timedelta(hours=1)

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
        self.full_scan_done = data.get("full_scan_done", False)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "pending": self.pending,
                "log": self.log[-MAX_LOG:],
                "ignored": self.ignored,
                "operations": self.operations,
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
    ) -> list[dict[str, Any]]:
        """Rows of one statistic, sums and changes in kWh, `start` in epoch seconds."""
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start,
            end,
            {statistic_id},
            period,
            {"energy": ENERGY_UNIT},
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
                rows = await self._read(statistic_id, context_start, None, "hour", {"change", "state", "sum"})
                found += find_glitches(
                    statistic_id,
                    rows,
                    self.max_kwh_per_hour,
                    skip,
                    previous_start=previous,
                    candidates_from=candidates_from,
                )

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
            except Exception:  # noqa: BLE001 - one failure must not hide the others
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

