"""Preview and confirmation of a rebuild through the guard, against an in-memory recorder.

Home Assistant is not installed for these tests, so the few modules guard.py
imports are replaced by small stand-ins that behave like the recorder of HA
2026.11/2026.12 where it matters here: `statistics_during_period` returns
`change` against the previous row, `async_adjust_statistics` shifts the
short-term rows from the given time and the hourly rows from that hour, and
`async_import_statistics` updates existing hours (upsert).
"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any, Generic, TypeVar

import pytest
from test_rebuild import ANCHOR, LAST, export_rows

H = 3600
EXPORT = "sensor.meter_total_energy_export"
COMP = "sensor.meter_total_energy_export_compensation"
PRICE = 2.5
HUGE = 1.51106675216578e20


# ------------------------------------------------------------ stand-ins


class FakeRecorder:
    def __init__(self) -> None:
        self.tables: dict[str, dict[str, dict[float, dict[str, Any]]]] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.adjusts: list[tuple[str, float, float, str]] = []
        self.imports: list[tuple[str, int]] = []

    async def async_add_executor_job(self, func, *args):
        return func(*args)

    async def async_block_till_done(self) -> None:
        return None

    def async_adjust_statistics(self, statistic_id, start, amount, unit) -> None:
        ts = start.timestamp()
        self.adjusts.append((statistic_id, ts, amount, unit))
        for row in self.tables[statistic_id]["5minute"].values():
            if row["start"] >= ts:
                row["sum"] = row["sum"] + amount
        for row in self.tables[statistic_id]["hour"].values():
            if row["start"] >= ts - ts % H:
                row["sum"] = row["sum"] + amount

    def read(self, statistic_id, start, end, period, types_):
        rows = sorted(self.tables.get(statistic_id, {}).get(period, {}).values(), key=lambda r: r["start"])
        out, previous = [], None
        for row in rows:
            if start.timestamp() <= row["start"] and (end is None or row["start"] < end.timestamp()):
                item = {"start": row["start"]}
                for key in ("state", "sum", "last_reset"):
                    if key in types_:
                        item[key] = row.get(key)
                if "change" in types_:
                    item["change"] = None if previous is None else row["sum"] - previous["sum"]
                out.append(item)
            previous = row
        return out


RECORDER = FakeRecorder()
STORES: dict[str, Any] = {}
NOW = [datetime(2026, 12, 11, 14, 20, tzinfo=UTC)]
NOTES: list[str] = []
T = TypeVar("T")


class Store(Generic[T]):
    def __init__(self, hass, version, key, **_kw) -> None:
        self.key = key

    async def async_load(self):
        return STORES.get(self.key)

    async def async_save(self, data) -> None:
        STORES[self.key] = data


def _module(name: str, **attrs: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


def _install() -> None:
    def statistics_during_period(hass, start, end, ids, period, units, types_):
        return {sid: RECORDER.read(sid, start, end, period, types_) for sid in ids}

    def get_metadata(hass, *, statistic_ids):
        return {sid: (1, dict(RECORDER.meta[sid])) for sid in statistic_ids if sid in RECORDER.meta}

    def async_import_statistics(hass, metadata, stats):
        assert metadata["source"] == "recorder"
        assert "mean_type" in metadata and "unit_class" in metadata
        table = RECORDER.tables[metadata["statistic_id"]]["hour"]
        for stat in stats:
            start = stat["start"]
            assert start.tzinfo is not None and start.minute == 0
            last_reset = stat.get("last_reset")
            table[start.timestamp()] = {
                "start": start.timestamp(),
                "state": stat.get("state"),
                "sum": stat.get("sum"),
                "last_reset": last_reset.timestamp() if last_reset else None,
            }
        RECORDER.imports.append((metadata["statistic_id"], len(stats)))

    def utc_from_timestamp(ts):
        return datetime.fromtimestamp(ts, UTC)

    _module("homeassistant")
    _module("homeassistant.components")
    _module(
        "homeassistant.components.persistent_notification",
        async_create=lambda hass, message, title=None, notification_id=None: NOTES.append(message),
    )
    sys.modules["homeassistant.components"].persistent_notification = sys.modules[  # type: ignore[attr-defined]
        "homeassistant.components.persistent_notification"
    ]
    _module("homeassistant.components.recorder", get_instance=lambda hass: RECORDER)
    _module("homeassistant.components.recorder.models", StatisticMeanType=types.SimpleNamespace(NONE=0))
    _module(
        "homeassistant.components.recorder.statistics",
        async_import_statistics=async_import_statistics,
        async_list_statistic_ids=None,
        get_metadata=get_metadata,
        statistics_during_period=statistics_during_period,
    )
    _module("homeassistant.config_entries", ConfigEntry=object)
    _module("homeassistant.core", CALLBACK_TYPE=object, HomeAssistant=object, callback=lambda f: f)
    _module("homeassistant.helpers")
    _module("homeassistant.helpers.event", async_call_later=None, async_track_time_interval=None)
    _module("homeassistant.helpers.storage", Store=Store)
    dt = _module(
        "homeassistant.util.dt",
        utcnow=lambda: NOW[0],
        utc_from_timestamp=utc_from_timestamp,
        as_local=lambda d: d.astimezone(UTC),
        as_utc=lambda d: d.astimezone(UTC),
        parse_datetime=datetime.fromisoformat,
    )
    _module("homeassistant.util", dt=dt)


_install()

from statistics_guard.guard import StatisticsGuard

# ------------------------------------------------------------- the data


def _load_friend_database() -> None:
    """Export with a destroyed sum after 7. 11., its compensation in CZK, 5-minute rows of 14:xx."""
    RECORDER.__init__()
    STORES.clear()
    NOTES.clear()
    hour = {r["start"]: dict(r) for r in export_rows()}
    # The hourly change the compensation follows, from the clean meter states.
    rows = sorted(hour.values(), key=lambda r: r["start"])
    comp: dict[float, dict[str, Any]] = {}
    state, last_reset = 120.0, datetime(2026, 11, 1, tzinfo=UTC).timestamp()
    for prev, row in pairwise(rows):
        start = row["start"]
        if start == ANCHOR + H:
            last_reset, state = start, 0.0  # restart with a bogus 1.958e23 hour
        elif start > ANCHOR:
            state += (row["state"] - prev["state"]) * PRICE
        comp[start] = {
            "start": start,
            "state": state,
            "sum": 5000.0 if start <= ANCHOR else 3.751610561393744e32,
            "last_reset": last_reset,
        }
    comp[ANCHOR]["state"] = 120.0
    hour_start = LAST + H  # 14:00 UTC, the running hour
    five = {}
    money5 = {}
    for k, state5 in enumerate((10574.90, 10574.90, 10574.91, 10574.91)):
        start = hour_start + k * 300
        five[start] = {"start": start, "state": state5, "sum": HUGE, "last_reset": None}
        money5[start] = {
            "start": start,
            "state": comp[LAST]["state"] + (state5 - 10574.90) * PRICE,
            "sum": 3.751610561393744e32,
            "last_reset": comp[LAST]["last_reset"],
        }
    RECORDER.tables = {EXPORT: {"hour": hour, "5minute": five}, COMP: {"hour": comp, "5minute": money5}}
    base = {"has_sum": True, "mean_type": 0, "name": None, "source": "recorder"}
    RECORDER.meta = {
        EXPORT: {**base, "statistic_id": EXPORT, "unit_class": "energy", "unit_of_measurement": "kWh"},
        COMP: {**base, "statistic_id": COMP, "unit_class": None, "unit_of_measurement": "CZK"},
    }


def _guard() -> StatisticsGuard:
    hass = types.SimpleNamespace(
        data={"energy": {"cost_sensors": {EXPORT: COMP}}},
        config=types.SimpleNamespace(language="cs"),
        states=types.SimpleNamespace(get=lambda _id: None),
    )
    entry = types.SimpleNamespace(entry_id="E1", data={"max_power_kw": 25.0}, options={})
    guard = StatisticsGuard(hass, entry)  # type: ignore[arg-type]
    guard.log = [
        {
            "id": f"{EXPORT}|{LAST - 5 * 24 * H}",
            "statistic_id": EXPORT,
            "start": LAST - 5 * 24 * H,
            "change": HUGE,
            "original_change": HUGE,
            "target_change": 0.0,
            "adjustments": [{"start": LAST - 5 * 24 * H, "amount": -HUGE, "unit": "kWh"}],
            "status": "verified",
        }
    ]
    return guard


@pytest.fixture(autouse=True)
def friend_database():
    _load_friend_database()
    NOW[0] = datetime(2026, 12, 11, 14, 20, tzinfo=UTC)


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ tests


def test_preview_writes_nothing():
    guard = _guard()
    summary = run(guard.async_rebuild_preview(EXPORT))
    assert summary is not None
    assert summary["anchor_sum"] == pytest.approx(2889.95)
    assert summary["last_sum_after"] == pytest.approx(2916.24)
    assert summary["money"]["statistic_id"] == COMP
    assert [q["price"] for q in summary["money"]["priced_hours"]] == [pytest.approx(PRICE)]
    assert RECORDER.adjusts == [] and RECORDER.imports == []
    assert "preview_id" in NOTES[-1]


def test_confirm_needs_the_preview_id():
    guard = _guard()
    run(guard.async_rebuild_preview(EXPORT))
    assert run(guard.async_rebuild_confirm("wrong")) is None
    assert RECORDER.adjusts == [] and RECORDER.imports == []


def test_confirm_rebuilds_both_tables_and_reads_back():
    guard = _guard()
    preview = run(guard.async_rebuild_preview(EXPORT))
    op = run(guard.async_rebuild_confirm(preview["preview_id"]))
    assert op is not None and op["status"] == "verified"
    # Export 5-minute sum of 1.5e20: two steps, exactly 0, then the target.
    export_adjusts = [a for a in RECORDER.adjusts if a[0] == EXPORT]
    assert [a[2] for a in export_adjusts] == [-HUGE, pytest.approx(2916.25)]
    assert all(a[1] == LAST + H for a in export_adjusts)
    assert RECORDER.tables[EXPORT]["5minute"][LAST + H + 900]["sum"] == pytest.approx(2916.25)
    assert RECORDER.tables[EXPORT]["hour"][LAST]["sum"] == pytest.approx(2916.24)
    assert RECORDER.tables[EXPORT]["hour"][ANCHOR + H]["sum"] == pytest.approx(2889.95 + 0.79)
    # Compensation: the restart hour is priced, the rest follows its states.
    comp = RECORDER.tables[COMP]["hour"]
    assert comp[ANCHOR + H]["sum"] == pytest.approx(5000.0 + 0.79 * PRICE)
    assert comp[LAST]["sum"] == pytest.approx(5000.0 + (2916.24 - 2889.95) * PRICE, abs=1e-3)
    assert comp[LAST]["last_reset"] == RECORDER.tables[COMP]["hour"][LAST]["last_reset"]
    assert RECORDER.tables[COMP]["5minute"][LAST + H + 900]["sum"] == pytest.approx(
        comp[LAST]["sum"] + 0.01 * PRICE, abs=1e-3
    )
    # Backup before writing, journal, the old huge fix can no longer be undone.
    backup = STORES[op["backup_key"]]
    assert backup["hour"][-1]["sum"] == 0.0
    assert backup["five_minute"][0]["sum"] == HUGE
    assert guard.log[0]["superseded_by"] == op["op_id"]
    assert run(guard.async_undo()) is None
    assert guard.rebuilds[-1]["status"] == "verified"


def test_second_rebuild_changes_nothing():
    guard = _guard()
    preview = run(guard.async_rebuild_preview(EXPORT))
    run(guard.async_rebuild_confirm(preview["preview_id"]))
    sums = {s: r["sum"] for s, r in RECORDER.tables[EXPORT]["hour"].items()}
    adjusts = len(RECORDER.adjusts)
    again = run(guard.async_rebuild_preview(EXPORT, datetime.fromtimestamp(ANCHOR, UTC)))
    op = run(guard.async_rebuild_confirm(again["preview_id"]))
    assert op["status"] == "verified"
    assert len(RECORDER.adjusts) == adjusts
    assert {s: r["sum"] for s, r in RECORDER.tables[EXPORT]["hour"].items()} == sums


def test_refused_near_the_hour_and_when_stale():
    guard = _guard()
    preview = run(guard.async_rebuild_preview(EXPORT))
    NOW[0] = datetime(2026, 12, 11, 14, 55, tzinfo=UTC)
    assert run(guard.async_rebuild_confirm(preview["preview_id"])) is None
    NOW[0] = datetime(2026, 12, 11, 15, 20, tzinfo=UTC)  # 14:00 was compiled after the preview
    assert run(guard.async_rebuild_confirm(preview["preview_id"])) is None
    assert RECORDER.adjusts == [] and RECORDER.imports == []
    assert guard.rebuilds == []


def test_refused_when_states_changed():
    guard = _guard()
    preview = run(guard.async_rebuild_preview(EXPORT))
    RECORDER.tables[EXPORT]["hour"][LAST - 10 * H]["state"] += 1.0
    assert run(guard.async_rebuild_confirm(preview["preview_id"])) is None
    assert RECORDER.adjusts == [] and RECORDER.imports == []


def test_unrebuildable_series_is_reported_not_written():
    guard = _guard()
    RECORDER.tables[EXPORT]["hour"][LAST - 10 * H]["state"] = 1.0  # state falls
    assert run(guard.async_rebuild_preview(EXPORT)) is None
    assert guard.preview["error"] == "state_falls"
    assert RECORDER.adjusts == [] and RECORDER.imports == []
