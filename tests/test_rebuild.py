"""Rebuild of destroyed series, with the numbers of review 02 (friend's GoodWe export)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise

import pytest
from statistics_guard.plan import log_counts, needs_reconstruction, undo_refusal
from statistics_guard.rebuild import (
    KIND_FLAT_SUM,
    KIND_MONEY,
    KIND_PRECISION,
    KIND_SUM_DROP,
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
    rows_match,
    safe_moment,
    short_term_steps,
    stale_reason,
    sum_lost_precision,
)

H = 3600
CET = timezone(timedelta(hours=1))  # Europe/Prague in November and December


def ts(*args: int) -> float:
    return datetime(*args, tzinfo=UTC).timestamp()


def month_of(start: float) -> str:
    return f"{datetime.fromtimestamp(start, CET):%Y-%m}"


ANCHOR = ts(2026, 11, 7, 9)  # 10:00 CET
ANCHOR_STATE = 10548.61
ANCHOR_SUM = 2889.95
# Meter states of the export at row starts (UTC), from review 02.
KEY_STATES = [
    (ts(2026, 10, 31, 22), 10525.97),  # last row before November (local)
    (ANCHOR, ANCHOR_STATE),
    (ts(2026, 11, 7, 10), 10549.40),  # sum fell to 0 here
    (ts(2026, 11, 30, 22), 10574.19),  # last row of November (local)
    (ts(2026, 12, 11, 13), 10574.90),  # last complete hour of the snapshot
]
LAST = KEY_STATES[-1][0]


def export_rows(gap: tuple[float, float] | None = None) -> list[dict]:
    """Hourly export as the friend's HA held it: right up to the anchor, sum 0 after."""
    rows = []
    for (t0, s0), (t1, s1) in pairwise(KEY_STATES):
        t = t0
        while t < t1:
            state = round(s0 + (s1 - s0) * (t - t0) / (t1 - t0), 2)
            rows.append({"start": t, "state": state})
            t += H
    rows.append({"start": LAST, "state": KEY_STATES[-1][1]})
    for row in rows:
        row["sum"] = round(ANCHOR_SUM + row["state"] - ANCHOR_STATE, 3) if row["start"] <= ANCHOR else 0.0
        row["last_reset"] = None
    if gap:
        rows = [r for r in rows if not gap[0] <= r["start"] < gap[1]]
    return rows


# --------------------------------------------------------------- diagnosis


def test_export_damage_found_and_anchor_before_it():
    rows = export_rows()
    diag = diagnose_series(rows)
    assert diag["damaged"]
    assert diag["first_damage"] == ts(2026, 11, 7, 10)
    assert diag["ranges"][0]["kind"] == KIND_SUM_DROP
    assert diag["counts"][KIND_FLAT_SUM] > 0
    anchor = find_anchor(rows, diag["first_damage"])
    assert anchor["start"] == ANCHOR
    assert anchor["state"] == ANCHOR_STATE
    assert anchor["sum"] == pytest.approx(ANCHOR_SUM)


def test_healthy_series_and_meter_jitter_are_not_damage():
    rows = [{"start": k * H, "state": 100 + k * 0.5, "sum": k * 0.5, "last_reset": None} for k in range(48)]
    assert not diagnose_series(rows)["damaged"]
    # A meter that falls by one digit (-0.01, 27. 6. 2026) moves the sum by the same.
    rows[10] = {**rows[10], "state": rows[9]["state"] - 0.01, "sum": rows[9]["sum"] - 0.01}
    rows[11] = {**rows[11], "state": rows[9]["state"] + 0.49, "sum": rows[9]["sum"] + 0.49}
    assert not diagnose_series(rows)["damaged"]


def test_sum_drop_and_flat_sum_from_review():
    rows = [
        {"start": 0, "state": 10574.22, "sum": 0.77},
        {"start": H, "state": 10574.22, "sum": 0.0},  # 1. 12. 15:00: state 0 / sum -0.77
        {"start": 2 * H, "state": 10574.28, "sum": 0.0},
        {"start": 3 * H, "state": 10574.29, "sum": 0.0},  # 3. 12.: state +0.01 / sum 0
    ]
    diag = diagnose_series(rows)
    assert [r["kind"] for r in diag["ranges"]] == [KIND_SUM_DROP, KIND_FLAT_SUM]
    assert diag["counts"] == {KIND_SUM_DROP: 1, KIND_FLAT_SUM: 2}


def test_precision_destroyed_sum():
    assert sum_lost_precision(3.68738266804912e16)  # spacing 8 kWh
    assert sum_lost_precision(1.51106675216578e20)  # spacing 32 768 kWh
    assert not sum_lost_precision(2916.24)
    rows = [
        {"start": 0, "state": 10574.61, "sum": 0.0},
        {"start": H, "state": 10574.61, "sum": 1.51106675216578e20},
    ]
    assert diagnose_series(rows)["counts"] == {KIND_PRECISION: 1}


def test_fixed_hours_are_skipped():
    # A glitch hour fixed to an estimate of 0 while the state moved 30.7 is not damage.
    rows = [{"start": 0, "state": 100.0, "sum": 10.0}, {"start": H, "state": 130.7, "sum": 10.0}]
    assert diagnose_series(rows)["damaged"]
    assert not diagnose_series(rows, skip_starts=[H])["damaged"]


def test_reset_is_not_damage():
    rows = [
        {"start": 0, "state": 500.0, "sum": 50.0},
        {"start": H, "state": 1.0, "sum": 51.0},  # meter reset to 0 and counted 1
        {"start": 2 * H, "state": 2.0, "sum": 52.0},
    ]
    assert not diagnose_series(rows)["damaged"]


def test_money_diagnosis_without_energy_limit():
    rows = [
        {"start": 0, "change": 4.2},
        {"start": H, "change": -3.1},  # negative price: fine
        {"start": 2 * H, "change": 1.95807461364258e23},
        {"start": 3 * H, "change": 60.0},  # 60 CZK in an hour: above 25 "kW", still money
    ]
    diag = diagnose_money(rows)
    assert diag["counts"] == {KIND_MONEY: 1}
    assert diag["first_damage"] == 2 * H


# ------------------------------------------------------------------ energy


def test_export_rebuild_matches_review():
    rows = export_rows()
    anchor = anchor_row(rows, ANCHOR)
    clean = rebuild_energy(rows, anchor, max_per_hour=25.0)
    assert clean[0]["start"] == ts(2026, 11, 7, 10)
    assert clean[-1]["start"] == LAST
    assert clean[-1]["sum"] == pytest.approx(2916.24)
    assert clean[-1]["state"] == 10574.90
    # Hour 7. 11. 11:00 CET: -2 889.95 before, +0.79 after.
    assert changes(clean, ANCHOR_SUM)[ts(2026, 11, 7, 10)] == pytest.approx(0.79)
    before = [r for r in rows if r["start"] <= ANCHOR] + clean
    months = monthly(before, rows[0]["sum"], month_of)
    assert months["2026-11"] == pytest.approx(48.22)
    assert months["2026-12"] == pytest.approx(0.71)
    damaged = monthly(rows, rows[0]["sum"], month_of)
    assert damaged["2026-11"] < -2800  # the sum fell to zero in November
    table = month_table(damaged, months)
    assert {"month": "2026-11", "before": round(damaged["2026-11"], 2), "after": 48.22} in table


def test_rebuild_twice_writes_the_same():
    rows = export_rows()
    clean = rebuild_energy(rows, anchor_row(rows, ANCHOR))
    again = rebuild_energy([r for r in rows if r["start"] <= ANCHOR] + clean, anchor_row(rows, ANCHOR))
    assert again == clean
    assert rows_match(clean, again, "sum", 1e-9)


def test_gap_stays_a_gap():
    gap = (ts(2026, 11, 20, 0), ts(2026, 11, 22, 0))
    rows = export_rows(gap)
    clean = rebuild_energy(rows, anchor_row(rows, ANCHOR), max_per_hour=25.0)
    assert not any(gap[0] <= r["start"] < gap[1] for r in clean)
    assert clean[-1]["sum"] == pytest.approx(2916.24)
    after_gap = next(r for r in clean if r["start"] == gap[1])
    assert changes(clean, ANCHOR_SUM)[after_gap["start"]] > 0


def test_refuses_falling_or_jumping_state():
    rows = export_rows()
    bad = [dict(r) for r in rows]
    k = next(i for i, r in enumerate(bad) if r["start"] == ts(2026, 12, 2, 17))
    bad[k]["state"] = 3.68738266804912e16  # hourly state caught mid-glitch
    with pytest.raises(RebuildError) as err:
        rebuild_energy(bad, anchor_row(bad, ANCHOR), max_per_hour=25.0)
    assert err.value.reason == "state_jumps"
    with pytest.raises(RebuildError) as err:
        rebuild_energy(bad, anchor_row(bad, ANCHOR))
    assert err.value.reason == "state_falls"


def test_anchor_checks():
    rows = export_rows()
    with pytest.raises(RebuildError):
        anchor_row(rows, ANCHOR + 1)
    with pytest.raises(RebuildError):
        find_anchor(rows, None)
    huge = [{"start": 0, "state": 1.0, "sum": 1e20}, {"start": H, "state": 1.0, "sum": 0.0}]
    with pytest.raises(RebuildError):
        find_anchor(huge, H)


# ------------------------------------------------------------------- money


def compensation(price_at, reset_hours: dict[float, float]) -> tuple[list[dict], dict, dict[float, float]]:
    """Compensation in CZK on top of the clean export; a restart begins a new cycle."""
    rows = export_rows()
    clean = rebuild_energy(rows, anchor_row(rows, ANCHOR))
    energy = changes(clean, ANCHOR_SUM)
    anchor = {"start": ANCHOR, "state": 120.0, "sum": 5000.0, "last_reset": ts(2026, 11, 1)}
    money, state, last_reset = [], anchor["state"], anchor["last_reset"]
    for row in clean:
        start = row["start"]
        if start in reset_hours:
            last_reset, state = start, reset_hours[start]  # bogus start of a new cycle
        else:
            state = state + energy[start] * price_at(start)
        money.append({"start": start, "state": state, "sum": 1e32, "last_reset": last_reset})
    return money, anchor, energy


def test_money_rebuild_prices_reset_hours():
    reset = ts(2026, 11, 7, 10)  # 7. 11. 11:00 CET: the 1.958e23 CZK hour
    later = ts(2026, 12, 1, 14)  # 1. 12. 15:00 CET
    money, anchor, energy = compensation(lambda t: 2.5, {reset: 0.0, later: 0.0})
    result = rebuild_money(money, anchor, energy)
    priced = {p["start"]: p for p in result["priced"]}
    assert set(priced) == {reset, later}
    assert priced[reset]["price"] == pytest.approx(2.5)
    assert priced[reset]["amount"] == pytest.approx(0.79 * 2.5)
    total = sum(energy.values()) * 2.5
    assert result["rows"][-1]["sum"] == pytest.approx(5000.0 + total, abs=1e-3)
    sums = changes(result["rows"], anchor["sum"])
    assert all(abs(v) <= 1000 for v in sums.values())


def test_money_negative_prices_are_valid():
    def price(t: float) -> float:
        return -0.5 if int(t // H) % 24 < 6 else 3.0

    money, anchor, energy = compensation(price, {})
    result = rebuild_money(money, anchor, energy)
    assert result["priced"] == []
    assert min(changes(result["rows"], anchor["sum"]).values()) < 0


def test_money_rejects_implausible_and_unpriced_hours():
    money, anchor, energy = compensation(lambda t: 2.5, {})
    money[5] = {**money[5], "state": money[4]["state"] + 1.95807461364258e23}
    with pytest.raises(RebuildError) as err:
        rebuild_money(money, anchor, energy)
    assert err.value.reason == "money_implausible"
    # A restart with no priced hour within three days cannot be priced.
    money, anchor, energy = compensation(lambda t: 2.5, {})
    lone = [{**money[0], "last_reset": ts(2026, 11, 7, 10)}]
    with pytest.raises(RebuildError) as err:
        rebuild_money(lone, anchor, {})
    assert err.value.reason == "no_price"


# -------------------------------------------------------------- short term


def test_two_step_adjust_for_destroyed_sum():
    current, target = 1.51106675216578e20, 2916.24
    # One step misses by thousands: the float spacing near 1.5e20 is 32 768.
    assert current + (target - current) != target
    steps = short_term_steps(current, target)
    assert steps == [-current, target]
    assert apply_steps(current, steps) == [0.0, target]


def test_one_step_for_small_sums_and_none_when_done():
    assert short_term_steps(0.0, 2916.24) == [2916.24]
    assert apply_steps(0.0, short_term_steps(0.0, 2916.24))[-1] == pytest.approx(2916.24)
    assert short_term_steps(2916.24, 2916.24) == []
    with pytest.raises(RebuildError):
        short_term_steps(float("nan"), 1.0)


def test_stale_and_boundary_checks():
    now = ts(2026, 12, 11, 14) + 20 * 60  # 14:20 UTC
    assert stale_reason(ts(2026, 12, 11, 13), now) is None
    assert stale_reason(ts(2026, 12, 11, 12), now) == "stale"
    assert stale_reason(None, now) == "stale"
    assert stale_reason(ts(2026, 12, 11, 13), ts(2026, 12, 11, 14) + 3 * 60) == "near_hour_boundary"
    assert stale_reason(ts(2026, 12, 11, 13), ts(2026, 12, 11, 14) + 55 * 60) == "near_hour_boundary"
    assert safe_moment(ts(2026, 12, 11, 14) + 8 * 60)
    assert not safe_moment(ts(2026, 12, 11, 14) + 51 * 60)


# ------------------------------------------------------------ legacy fixes


def legacy_export(**extra) -> dict:
    return {
        "id": "sensor.meter_total_energy_export|1796760000",
        "statistic_id": "sensor.meter_total_energy_export",
        "start": 1796760000.0,
        "change": 1.51106675216578e20,
        "original_change": 1.51106675216578e20,
        "target_change": 0.0,
        "adjustments": [{"start": 1796760000.0, "amount": -1.51106675216578e20, "unit": "kWh"}],
        "status": "verified",
        "five_minute": "spike",
        **extra,
    }


def test_undo_of_huge_legacy_fix_is_refused():
    entry = legacy_export()
    assert needs_reconstruction(entry)
    assert undo_refusal(entry) == "precision"
    assert undo_refusal(legacy_export(superseded_by="op1")) == "superseded"
    assert not needs_reconstruction(legacy_export(superseded_by="op1"))
    small = {"change": 87.4, "original_change": 87.4,
             "adjustments": [{"start": 0.0, "amount": -87.05, "unit": "kWh"}]}
    assert undo_refusal(small) is None


def test_log_counts():
    log = [
        legacy_export(),
        legacy_export(status="unknown"),
        {"status": "verified", "five_minute": "clean", "change": 1.0, "adjustments": []},
        legacy_export(superseded_by="op1"),
    ]
    counts = log_counts(log)
    assert counts["verified"] == 3
    assert counts["unknown"] == 1
    assert counts["five_minute_spikes"] == 3
    assert counts["needs_reconstruction"] == 2
    assert counts["superseded"] == 1
