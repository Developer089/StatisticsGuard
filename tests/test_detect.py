"""Detector regression tests with the numbers of docs/reviews/01-fix-not-applied.md."""

from __future__ import annotations

from statistics_guard.detect import HOUR, find_glitches, hours_between

EVCC = "sensor.evcc_pres_cestu_charge_total_import"
EVCC_PREVIOUS = 1795896000  # 2026-11-28 20:00 UTC
EVCC_ROW = 1796220000  # 2026-12-02 14:00 UTC
LIMIT = 25.0


def evcc_rows() -> list[dict]:
    return [
        {"start": EVCC_PREVIOUS, "change": 0.0, "state": 9807.793, "sum": 3354.547},
        {"start": EVCC_ROW, "change": 42.171, "state": 9849.964, "sum": 3396.718},
    ]


def test_evcc_gap_is_90_hours():
    assert hours_between(EVCC_PREVIOUS, EVCC_ROW) == 90


def test_evcc_whole_history_is_no_glitch():
    assert find_glitches(EVCC, evcc_rows(), LIMIT) == []


def test_evcc_window_with_real_predecessor_is_no_glitch():
    # A limited scan that only returns the 2 Dec row, given the real previous row.
    rows = evcc_rows()[1:]
    assert find_glitches(EVCC, rows, LIMIT, previous_start=EVCC_PREVIOUS) == []


def test_evcc_window_without_predecessor_is_review_only():
    # The 0.2 behaviour assumed one hour here and corrected 42.171 kWh.
    found = find_glitches(EVCC, evcc_rows()[1:], LIMIT)
    assert len(found) == 1
    assert found[0]["hours_covered"] is None
    assert found[0]["needs_review"] is True
    assert "previous_row_unknown" in found[0]["review_reasons"]


def test_full_and_limited_scan_agree():
    base = 1796000000 - 1796000000 % HOUR
    rows = [{"start": base + k * HOUR, "change": 1.0, "state": 100.0 + k, "sum": 50.0 + k} for k in range(24 * 8)]
    rows[150]["change"] = 8000.0
    full = find_glitches("sensor.x", rows, LIMIT)
    window = rows[100:]
    limited = find_glitches(
        "sensor.x", window, LIMIT, previous_start=rows[99]["start"], candidates_from=rows[120]["start"]
    )
    assert [f["id"] for f in full] == [f["id"] for f in limited] == [f"sensor.x|{rows[150]['start']}"]
    assert full[0]["estimate"] == limited[0]["estimate"] == 1.0
    assert limited[0]["hours_covered"] == 1


def test_context_rows_are_not_candidates():
    rows = [{"start": k * HOUR, "change": 9000.0 if k == 1 else 0.5} for k in range(5)]
    assert find_glitches("s", rows, LIMIT, previous_start=-HOUR, candidates_from=2 * HOUR) == []


def test_pv_glitch_hour_found_with_estimate_and_target():
    # PV #9: 2026-12-08 19:00 UTC, 10 943.3 kWh, night -> estimate 0.
    start = 1796756400
    rows = [{"start": start + k * HOUR, "change": 0.0} for k in range(-80, 80)]
    rows[80]["change"] = 10943.3
    found = find_glitches("sensor.growatt_mod_pv_energy_total", rows, LIMIT)
    assert len(found) == 1
    f = found[0]
    assert f["start"] == start
    assert f["estimate"] == f["target_change"] == 0.0
    assert f["adjustment"] == -10943.3
    assert "needs_review" not in f


def test_skip_ids():
    rows = [{"start": 0, "change": 0.0}, {"start": HOUR, "change": 500.0}]
    assert find_glitches("s", rows, LIMIT, {"s|3600"}) == []


def test_giant_jump_is_review_for_precision():
    # 1e20 kWh: float64 sums cannot take a correction of that size exactly.
    rows = [{"start": 0, "change": 0.1, "sum": 10.0}, {"start": HOUR, "change": 1e20, "sum": 1e20}]
    found = find_glitches("s", rows, LIMIT)
    assert found[0]["needs_review"] is True
    assert "precision" in found[0]["review_reasons"]


def test_jump_taken_back_later_is_review():
    # +5000 then -5000 two hours later: the pair cancels in the sum.
    rows = [
        {"start": 0, "change": 0.1},
        {"start": HOUR, "change": 5000.0},
        {"start": 2 * HOUR, "change": 0.1},
        {"start": 3 * HOUR, "change": -5000.0},
    ]
    found = find_glitches("s", rows, LIMIT)
    assert len(found) == 1
    assert "paired_drop" in found[0]["review_reasons"]


def test_repeated_jumps_each_reported():
    rows = [{"start": k * HOUR, "change": 3000.0 if k % 10 == 5 else 0.2} for k in range(60)]
    found = find_glitches("s", rows, LIMIT)
    assert len(found) == 6
    assert all(not f.get("needs_review") for f in found)
