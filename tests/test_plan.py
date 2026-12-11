"""Planning, residual, 5-minute placement, probes and storage migration."""

from __future__ import annotations

import pytest
from statistics_guard.plan import (
    TABLE_5MIN,
    TABLE_HOUR,
    applied_steps,
    classify_fix,
    expected_sums,
    five_minute_clean,
    five_minute_deltas,
    legacy_adjustment,
    migrate_storage,
    place_correction,
    probe_points,
    revalidate,
    reverse,
    target_change,
)

LIMIT = 25.0
PV_HOUR = 1796756400  # 2026-12-08 19:00 UTC
PV_JUMP = PV_HOUR + 40 * 60  # 19:40 UTC


def pv_rows_before_fix() -> list[dict]:
    """5-minute sums of PV #9 as they were before any correction (18:55-19:55 UTC)."""
    rows = [{"start": PV_HOUR - 300, "sum": 391.3}]
    for k in range(12):
        start = PV_HOUR + k * 300
        rows.append({"start": start, "sum": 391.3 if start < PV_JUMP else 11334.6})
    return rows


# ------------------------------------------------------------------ targets


def test_target_and_legacy_adjustment():
    assert target_change({"change": 87.4, "estimate": 0.35}) == 0.35
    assert target_change({"change": 87.4, "estimate": 0.35, "target_change": 0.2}) == 0.2
    assert legacy_adjustment({"change": 87.4, "estimate": 0.35}) == pytest.approx(-87.05)
    assert legacy_adjustment({"change": 87.4, "estimate": 0.35, "adjustment": -87.05}) == -87.05
    # Missing estimate and adjustment: estimate 0 -> -change.
    assert legacy_adjustment({"change": 10.0}) == -10.0


def test_revalidate_residual_not_original_amount():
    issue = {"change": 10943.3, "estimate": 0.0, "adjustment": -10943.3}
    # Someone already took 943.3 off: only the residual is sent.
    check = revalidate(issue, 10000.0, 1.0, LIMIT)
    assert check == {"action": "fix", "amount": -10000.0, "reason": "residual"}


def test_revalidate_done_and_conflicts():
    issue = {"change": 87.4, "estimate": 0.35}
    assert revalidate(issue, 0.35, 1.0, LIMIT)["action"] == "done"
    assert revalidate(issue, None, 1.0, LIMIT)["action"] == "conflict"
    # Changed by someone else to a plausible value that is not our target.
    assert revalidate(issue, 3.0, 1.0, LIMIT)["action"] == "conflict"
    # Unchanged, but the real gap shows it was possible.
    assert revalidate(issue, 87.4, 90.0, LIMIT)["action"] == "not_a_glitch"
    assert revalidate(issue, 87.4, None, LIMIT)["action"] == "review"


def test_revalidate_evcc_with_real_gap():
    issue = {"change": 42.171, "estimate": 0.0}
    assert revalidate(issue, 42.171, 90.0, LIMIT)["action"] == "not_a_glitch"


def test_revalidate_precision():
    check = revalidate({"change": 1e20, "estimate": 0.0}, 1e20, 1.0, LIMIT, 1e20)
    assert check["action"] == "review"
    assert check["reason"] == "precision"


# -------------------------------------------------------- 5-minute placement


def test_pv9_correction_goes_to_the_jump_row():
    plan = place_correction(PV_HOUR, 10943.3, 0.0, pv_rows_before_fix(), LIMIT, "kWh")
    assert plan["resolution"] == TABLE_5MIN
    assert plan["five_minute"] == "placed"
    assert plan["adjustments"] == [{"start": PV_JUMP, "amount": -10943.3, "unit": "kWh"}]
    assert plan["target_change"] == 0.0


def test_corrected_rows_are_clean():
    rows = pv_rows_before_fix()
    adj = place_correction(PV_HOUR, 10943.3, 0.0, rows, LIMIT, "kWh")["adjustments"][0]
    after = [{**r, "sum": r["sum"] + (adj["amount"] if r["start"] >= adj["start"] else 0)} for r in rows]
    assert five_minute_clean(after, PV_HOUR, LIMIT) is True
    # The 0.2 way: correction at the hour start leaves a negative step and the spike.
    hour_way = [{**r, "sum": r["sum"] + (-10943.3 if r["start"] >= PV_HOUR else 0)} for r in rows]
    assert five_minute_clean(hour_way, PV_HOUR, LIMIT) is False


def test_missing_predecessor_falls_back_to_hour():
    rows = pv_rows_before_fix()[1:]
    plan = place_correction(PV_HOUR, 10943.3, 0.0, rows, LIMIT, "kWh")
    assert plan["resolution"] == TABLE_HOUR
    assert plan["adjustments"][0]["start"] == PV_HOUR
    assert five_minute_deltas(rows, PV_HOUR) is None


def test_missing_row_falls_back_to_hour():
    rows = [r for r in pv_rows_before_fix() if r["start"] != PV_HOUR + 600]
    assert place_correction(PV_HOUR, 10943.3, 0.0, rows, LIMIT, "kWh")["five_minute"] == "unavailable"


def test_two_jumps_are_split_not_put_at_hour_start():
    """Battery 11. 12. 04:00 CET: several shots in one hour, 5-minute data available."""
    rows = pv_rows_before_fix()
    for r in rows:
        if r["start"] >= PV_HOUR + 300:
            r["sum"] += 0.1  # real energy at :05
        if r["start"] >= PV_HOUR + 600:
            r["sum"] += 5000.0
    change = rows[-1]["sum"] - rows[0]["sum"]
    plan = place_correction(PV_HOUR, change, 0.0, rows, LIMIT, "kWh")
    assert plan["five_minute"] == "split"
    assert plan["resolution"] == TABLE_5MIN
    assert [a["start"] for a in plan["adjustments"]] == [PV_HOUR + 600, PV_JUMP]
    assert [a["amount"] for a in plan["adjustments"]] == pytest.approx([-5000.0, -10943.3])
    assert plan["target_change"] == pytest.approx(0.1)
    after = [
        {**r, "sum": r["sum"] + sum(a["amount"] for a in plan["adjustments"] if r["start"] >= a["start"])}
        for r in rows
    ]
    assert five_minute_clean(after, PV_HOUR, LIMIT) is True


def test_inconsistent_hour_is_not_written():
    plan = place_correction(PV_HOUR, 500.0, 0.0, pv_rows_before_fix(), LIMIT, "kWh")
    assert plan["five_minute"] == "inconsistent"
    assert plan["adjustments"] == []


def test_no_negative_five_minute_increment():
    # Real 0.5 kWh before the jump, estimate 0.2: the jump row ends at 0, not -0.3.
    rows = pv_rows_before_fix()
    for r in rows:
        if r["start"] >= PV_HOUR + 300:
            r["sum"] += 0.5
    change = rows[-1]["sum"] - rows[0]["sum"]
    plan = place_correction(PV_HOUR, change, 0.2, rows, LIMIT, "kWh")
    assert plan["adjustments"][0]["start"] == PV_JUMP
    assert plan["adjustments"][0]["amount"] == pytest.approx(-10943.3)
    assert plan["target_change"] == pytest.approx(0.5)


def test_jump_at_full_hour():
    rows = [{"start": PV_HOUR - 300, "sum": 10.0}] + [
        {"start": PV_HOUR + k * 300, "sum": 9010.0} for k in range(12)
    ]
    plan = place_correction(PV_HOUR, 9000.0, 0.0, rows, LIMIT, "kWh")
    assert plan["resolution"] == TABLE_5MIN
    assert plan["adjustments"][0]["start"] == PV_HOUR


# ------------------------------------------------------------------ probes


def test_pv9_probes_and_checkpoints():
    adjustments = [{"start": PV_JUMP, "amount": -10943.3, "unit": "kWh"}]
    assert probe_points(adjustments, with_5min=True) == [(TABLE_HOUR, PV_HOUR), (TABLE_5MIN, PV_JUMP)]
    probes = [
        {"table": TABLE_HOUR, "start": PV_HOUR, "sum": 11334.6},
        {"table": TABLE_5MIN, "start": PV_JUMP, "sum": 11334.6},
    ]
    assert expected_sums(probes, adjustments, 1) == pytest.approx([391.3, 391.3])
    assert applied_steps(probes, adjustments, [11334.6, 11334.6]) == 0
    assert applied_steps(probes, adjustments, [391.3, 391.3]) == 1
    # Anything else: someone else wrote, stop.
    assert applied_steps(probes, adjustments, [391.3, 11334.6]) is None
    assert applied_steps(probes, adjustments, [None, None]) is None


def test_review_compensation_checkpoints():
    """The two-step move of PV #9 from review 01: +X at 19:00, then -X at 19:40."""
    x = 10943.3
    adjustments = [
        {"start": PV_HOUR, "amount": x, "unit": "kWh"},
        {"start": PV_JUMP, "amount": -x, "unit": "kWh"},
    ]
    probes = [
        {"table": TABLE_HOUR, "start": PV_HOUR, "sum": 11334.6},
        {"table": TABLE_5MIN, "start": PV_HOUR, "sum": 391.3},
        {"table": TABLE_5MIN, "start": PV_JUMP, "sum": 11334.6},
    ]
    assert expected_sums(probes, adjustments, 1) == pytest.approx([22277.9, 11334.6, 22277.9])
    assert expected_sums(probes, adjustments, 2) == pytest.approx([11334.6, 11334.6, 11334.6])
    assert applied_steps(probes, adjustments, [22277.9, 11334.6, 22277.9]) == 1
    assert applied_steps(probes, adjustments, [11334.6, 11334.6, 11334.6]) == 2


def test_reverse_undoes_exactly():
    adjustments = [{"start": PV_JUMP, "amount": -10943.3, "unit": "kWh"}]
    assert reverse(adjustments) == [{"start": PV_JUMP, "amount": 10943.3, "unit": "kWh"}]


def test_classify_fix():
    assert classify_fix(0.35, 87.4, 0.35) == "applied"
    assert classify_fix(87.4, 87.4, 0.35) == "not_applied"
    assert classify_fix(5.0, 87.4, 0.35) == "unknown"
    assert classify_fix(None, 87.4, 0.35) == "unknown"


# ----------------------------------------------------------------- storage


def test_migration_from_version_1_classifies_only():
    old = {
        "pending": [{"id": "s|1", "statistic_id": "s", "start": 1.0, "change": 30.0, "estimate": 1.0}],
        "log": [
            {
                "id": "sensor.growatt_mod_battery_discharge_total|1786802400",
                "statistic_id": "sensor.growatt_mod_battery_discharge_total",
                "start": 1786802400.0,
                "change": 87.4,
                "estimate": 0.35,
                "adjustment": -87.05,
                "hours_covered": 1.0,
                "fixed_at": "2026-11-28T10:04:59+00:00",
                "mode": "manual",
            },
            {"id": "s|2", "statistic_id": "s", "start": 7200.0, "change": 50.0},
        ],
        "ignored": [],
        "full_scan_done": True,
    }
    new = migrate_storage(1, old, "kWh")
    first = new["log"][0]
    assert first["status"] == "legacy"
    assert first["original_change"] == 87.4
    assert first["target_change"] == pytest.approx(0.35)
    assert first["adjustments"] == [{"start": 1786802400.0, "amount": -87.05, "unit": "kWh"}]
    assert first["verified_change"] is None
    second = new["log"][1]
    assert second["adjustment"] == -50.0
    assert second["target_change"] == 0.0
    assert new["pending"][0]["target_change"] == 1.0
    assert new["operations"] == []
    assert new["full_scan_done"] is True


def test_migration_of_current_version_is_identity():
    data = {"log": [], "pending": [], "operations": [{"op_id": "x"}]}
    assert migrate_storage(2, data, "kWh") == data
